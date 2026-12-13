import asyncio
import json
import os
import random
import time
from collections import deque
from datetime import datetime
from zoneinfo import ZoneInfo
from playwright.async_api import async_playwright

LIKED_SONGS_URL = "https://open.spotify.com/collection/tracks"
COOKIES_JSON = os.getenv("SPOTIFY_COOKIES", "[]")
MAX_RUNTIME_SECONDS = int(os.getenv("MAX_RUNTIME_SECONDS", "14400"))  # 4 hours active playback
CYCLE_INDEX = int(os.getenv("CYCLE_INDEX", "0"))
LOCAL_TZ = ZoneInfo("Asia/Kathmandu")


def log(msg: str):
    now_local = datetime.now(LOCAL_TZ).strftime("%Y-%m-%d %H:%M:%S %Z")
    print(f"[{now_local}] {msg}", flush=True)


def normalize_cookies(raw_cookies):
    cleaned = []
    for c in raw_cookies:
        cookie = {
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain", ".spotify.com"),
            "path": c.get("path", "/"),
            "secure": c.get("secure", True),
            "httpOnly": c.get("httpOnly", False),
        }
        same_site = str(c.get("sameSite", "Lax")).capitalize()
        cookie["sameSite"] = same_site if same_site in ["Strict", "Lax", "None"] else "Lax"
        if "expirationDate" in c and c["expirationDate"]:
            cookie["expires"] = int(c["expirationDate"])
        cleaned.append(cookie)
    return cleaned


async def ensure_shuffle_on(page) -> bool:
    selectors = [
        '[data-testid="control-button-shuffle"]',
        'button[aria-label*="shuffle" i]',
        '[data-testid="action-bar-row"] button[aria-label*="shuffle" i]',
    ]
    for sel in selectors:
        try:
            btn = page.locator(sel).first
            if await btn.count() > 0 and await btn.is_visible(timeout=1500):
                checked = (await btn.get_attribute("aria-checked") or "").lower()
                pressed = (await btn.get_attribute("aria-pressed") or "").lower()
                label = (await btn.get_attribute("aria-label") or "").lower()

                is_off = (
                    checked == "false"
                    or pressed == "false"
                    or "enable shuffle" in label
                )
                if is_off:
                    await btn.scroll_into_view_if_needed()
                    await btn.click(timeout=3000)
                    await asyncio.sleep(0.8)
                    return True
                return False
        except Exception:
            pass
    return False


async def is_player_paused(page) -> bool:
    try:
        btn = page.locator('[data-testid="control-button-playpause"]').first
        if await btn.count() > 0 and await btn.is_visible(timeout=1000):
            aria = (await btn.get_attribute("aria-label") or "").lower()
            return "play" in aria and "pause" not in aria
    except Exception:
        pass
    return False


async def click_play_control(page) -> bool:
    for selector in [
        '[data-testid="control-button-playpause"]',
        '[data-testid="action-bar-row"] [data-testid="play-button"]',
    ]:
        try:
            btn = page.locator(selector).first
            if await btn.count() > 0 and await btn.is_visible(timeout=1500):
                await btn.scroll_into_view_if_needed()
                await btn.click(timeout=3000)
                return True
        except Exception:
            pass
    return False


async def get_current_track(page) -> str:
    selectors = [
        '[data-testid="context-item-info-title"]',
        '[data-testid="now-playing-widget"] [data-testid="context-item-link"]',
        '[data-testid="now-playing-widget"] a[href*="/track/"]',
        'footer [data-testid="context-item-link"]',
    ]
    for sel in selectors:
        try:
            el = page.locator(sel).first
            if await el.count() > 0 and await el.is_visible(timeout=1000):
                text = (await el.inner_text()).strip()
                if text:
                    return text
        except Exception:
            pass
    return ""


async def get_playback_position(page) -> str:
    try:
        pos_el = page.locator('[data-testid="playback-position"]').first
        if await pos_el.count() > 0 and await pos_el.is_visible(timeout=1000):
            return (await pos_el.inner_text()).strip()
    except Exception:
        pass
    return ""


async def skip_forward(page) -> bool:
    try:
        next_btn = page.locator('[data-testid="control-button-skip-forward"]').first
        if await next_btn.count() > 0 and await next_btn.is_visible(timeout=1000):
            disabled = await next_btn.get_attribute("disabled")
            aria_disabled = (await next_btn.get_attribute("aria-disabled") or "").lower()
            if disabled is None and aria_disabled != "true":
                await next_btn.click(timeout=3000)
                return True
    except Exception:
        pass
    return False


async def run_player():
    raw_cookies = json.loads(COOKIES_JSON)
    if not raw_cookies:
        raise RuntimeError("SPOTIFY_COOKIES secret is empty.")

    cookies = normalize_cookies(raw_cookies)
    start_time = time.time()

    recent_tracks = deque(maxlen=10)
    last_track = ""
    last_pos = ""
    stalled_checks = 0

    async with async_playwright() as p:
        browser = await p.chromium.launch(
            executable_path="/usr/bin/google-chrome",
            headless=False,
            args=[
                "--no-sandbox",
                "--disable-dev-shm-usage",
                "--disable-blink-features=AutomationControlled",
                "--autoplay-policy=no-user-gesture-required",
                "--window-size=1280,800",
            ],
        )

        context = await browser.new_context(
            viewport={"width": 1280, "height": 800},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        )
        await context.add_cookies(cookies)
        page = await context.new_page()

        log(f"Cycle #{CYCLE_INDEX} | Opening Liked Songs (Shuffle mode): {LIKED_SONGS_URL}")
        await page.goto(LIKED_SONGS_URL, wait_until="domcontentloaded", timeout=60000)
        await asyncio.sleep(15)

        # Dismiss cookie banner if present
        try:
            accept_btn = page.locator("#onetrust-accept-btn-handler")
            if await accept_btn.is_visible(timeout=3000):
                await accept_btn.click()
                log("Dismissed cookie banner.")
        except Exception:
            pass

        # Set volume to ~8% (above 0%)
        try:
            vol_bar = page.locator('[data-testid="volume-bar"] input[type="range"]')
            if await vol_bar.count() > 0:
                await vol_bar.fill("0.08")
                log("Set volume to 8%.")
        except Exception:
            pass

        # Start Liked Songs playback from action bar
        started = False
        for attempt in range(6):
            try:
                liked_play = page.locator('[data-testid="action-bar-row"] [data-testid="play-button"]').first
                if await liked_play.count() > 0 and await liked_play.is_visible(timeout=2000):
                    await liked_play.scroll_into_view_if_needed()
                    await liked_play.click(timeout=5000)
                    log(f"Clicked Liked Songs Play button (attempt {attempt + 1}).")
                    started = True
                    break
            except Exception as e:
                log(f"Waiting for Liked Songs Play button (attempt {attempt + 1}/6): {e}")
            await asyncio.sleep(3)

        if not started:
            log("Liked Songs Play button not found; trying play control.")
            await click_play_control(page)

        await asyncio.sleep(4)

        # Enable Shuffle after queue initializes, then jump to a shuffled track
        if await ensure_shuffle_on(page):
            log("Enabled Shuffle on Liked Songs.")
            await asyncio.sleep(1.5)
            if await skip_forward(page):
                log("Skipped once after enabling Shuffle to start on a shuffled track.")

        await asyncio.sleep(4)
        initial_track = await get_current_track(page)
        if initial_track:
            recent_tracks.append(initial_track)
            last_track = initial_track
        last_pos = await get_playback_position(page)

        loop_counter = 0
        while (time.time() - start_time) < MAX_RUNTIME_SECONDS:
            try:
                loop_counter += 1

                # 1. Dismiss specific listening prompts only
                for selector in [
                    'button:has-text("Continue")',
                    'button:has-text("Keep listening")',
                ]:
                    btn = page.locator(selector).first
                    if await btn.count() > 0 and await btn.is_visible(timeout=500):
                        await btn.click()
                        log(f"Dismissed prompt ({selector}).")

                # 2. Re-enforce Shuffle if Spotify turns it off
                if await ensure_shuffle_on(page):
                    log("Re-enabled Shuffle.")

                # 3. Keep Repeat active if off
                repeat_btn = page.locator('[data-testid="control-button-repeat"]').first
                if await repeat_btn.count() > 0 and await repeat_btn.is_visible(timeout=1000):
                    if await repeat_btn.get_attribute("aria-checked") == "false":
                        await repeat_btn.click()
                        log("Enabled Repeat.")

                # 4. Check track & position progress
                current_track = await get_current_track(page)
                current_pos = await get_playback_position(page)

                if current_track and current_track != last_track:
                    if current_track in recent_tracks and len(recent_tracks) >= 2:
                        if await skip_forward(page):
                            log(f"Skipped recently played track: '{current_track}'")
                            await asyncio.sleep(2)
                            current_track = await get_current_track(page) or current_track
                            current_pos = await get_playback_position(page)
                    recent_tracks.append(current_track)
                    last_track = current_track
                    stalled_checks = 0

                # 5. If paused or position hasn't moved across checks, recover cleanly
                paused = await is_player_paused(page)
                pos_unchanged = bool(current_pos) and current_pos == last_pos

                if paused or pos_unchanged:
                    stalled_checks += 1
                    if stalled_checks == 1:
                        if await click_play_control(page):
                            log(f"Player paused/stalled at {current_pos or 'n/a'} -> clicked Play.")
                    elif stalled_checks == 4:
                        log(f"Position still stuck at {current_pos or 'n/a'} -> reloading Liked Songs page.")
                        await page.goto(LIKED_SONGS_URL, wait_until="domcontentloaded", timeout=60000)
                        await asyncio.sleep(12)
                        await click_play_control(page)
                        await ensure_shuffle_on(page)
                    elif stalled_checks >= 8 and stalled_checks % 8 == 0:
                        log(
                            f"Playback not advancing (pos={current_pos or 'n/a'}). "
                            "Spotify Web Player on the runner may need fresh cookies or active playback transfer."
                        )
                else:
                    stalled_checks = 0

                if current_pos:
                    last_pos = current_pos

                # 6. Periodic status log every ~60s (4 loops * 15s)
                if loop_counter % 4 == 0:
                    mins = round((time.time() - start_time) / 60, 1)
                    log(f"[{mins}m] Track: '{current_track or 'Unknown'}' | Pos: {current_pos or 'n/a'}")

                # 7. Occasional natural skip (~every 3 hours)
                if loop_counter % 720 == 0 and random.random() < 0.35:
                    if await skip_forward(page):
                        log("Performed occasional track skip.")

            except Exception as err:
                log(f"Watchdog caught error: {err}")

            await asyncio.sleep(15 + random.uniform(-2, 3))

        log("4-hour Liked Songs playback window complete. Closing browser for rest period.")
        await browser.close()


if __name__ == "__main__":
    asyncio.run(run_player())