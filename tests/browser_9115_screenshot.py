#!/usr/bin/env python3
"""One-off evidence shot for #9243 / #9115 (NOT a repo test — throwaway).

Drives the REAL WebUI server + REAL Chromium, opens Settings > Preferences
(the Voice fields), makes localStorage.setItem throw QuotaExceededError via an
INIT SCRIPT (so hydration cannot write before the refusal), then switches the
TTS engine selector browser -> edge and captures what the UI actually shows.

Run:
    SHOT_ARTIFACT_DIR=<repo>/artifacts-9115 \
      <python-with-playwright> tests/browser_9115_screenshot.py

Env:
    SHOT_PANELS_MASTER=1  -> copy master's static/panels.js over the worktree's
                             before booting, to capture the BEFORE behaviour.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ARTIFACT_DIR = Path(os.environ.get("SHOT_ARTIFACT_DIR", str(REPO_ROOT / "artifacts-9115")))
TAG = os.environ.get("SHOT_TAG", "after-fix")
SCREENSHOT = ARTIFACT_DIR / f"{TAG}.png"

# Runs before ANY page script. Refusal is ON by default and can be lifted for a
# single allow-listed write, so the "previous engine" cache entry can be seeded
# exactly as a real browser would have it while every later write is refused.
INIT_SCRIPT = """
(() => {
  const origSetItem = Storage.prototype.setItem;
  window.__refuseWrites = true;
  window.__refusedWrites = [];
  window.__seedWrite = function (key, value) {
    // one-shot allow-listed seed write, refusal re-armed immediately after
    origSetItem.call(window.localStorage, key, value);
  };
  Storage.prototype.setItem = function (key, value) {
    if (this === window.localStorage && window.__refuseWrites) {
      window.__refusedWrites.push(String(key));
      throw new DOMException('QuotaExceededError', 'QuotaExceededError');
    }
    return origSetItem.call(this, key, value);
  };

  // Give the BROWSER engine a recognisable catalog so the "previous engine"
  // voices are visibly browser-owned. Headless Chromium exposes no voices.
  const fakeVoices = [
    { name: 'Old Voice', lang: 'en-US', default: true, localService: true, voiceURI: 'Old Voice' },
    { name: 'New Voice', lang: 'en-GB', default: false, localService: true, voiceURI: 'New Voice' },
    { name: 'Third Voice', lang: 'en-AU', default: false, localService: true, voiceURI: 'Third Voice' },
  ];
  try {
    Object.defineProperty(window.speechSynthesis, 'getVoices', {
      configurable: true,
      writable: true,
      value: () => fakeVoices,
    });
  } catch (_) {}
})();
"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_health(base_url: str, timeout: float = 45.0, proc=None) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(base_url + "/health", timeout=2) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, OSError):
            pass
        time.sleep(0.25)
    return False


def _start_webui_server(repo_root: Path, env: dict, artifact_dir: Path):
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    run_env = dict(env)
    run_env["HERMES_WEBUI_PORT"] = str(port)
    log_path = artifact_dir / f"server-{TAG}.log"
    log = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(repo_root / "server.py")],
        cwd=repo_root,
        env=run_env,
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    if _wait_for_health(base_url, proc=proc):
        return proc, log, log_path, base_url
    proc.terminate()
    try:
        proc.wait(timeout=8)
    except subprocess.TimeoutExpired:
        proc.kill()
    log.close()
    tail = log_path.read_text(encoding="utf-8", errors="replace")[-3000:]
    raise RuntimeError(f"WebUI server did not become healthy; log tail:\n{tail}")


def main() -> int:
    ARTIFACT_DIR.mkdir(parents=True, exist_ok=True)
    # Keep scratch state OUT of the auto-pruned cache dir (uv extraction failed
    # there once because the tree vanished mid-download).
    state_dir = Path(tempfile.mkdtemp(prefix=f"shot9115-{TAG}-", dir=str(ARTIFACT_DIR)))
    # Browser-only mode: an AGENT_DIR with no run_agent.py keeps startup from
    # triggering the isolated Hermes runtime install. Same shape as
    # tests/browser_session_row_activation.py / browser_settle_visibility_7676.py.
    agent_dir = state_dir / "no-agent"
    workspace_dir = state_dir / "workspace"
    agent_dir.mkdir()
    workspace_dir.mkdir()

    # Only PATH/SYSTEMROOT/TMPDIR survive: inheriting HOME would let discovery
    # find the real hermes-agent and re-trigger the runtime install.
    env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TMPDIR") if k in os.environ}
    env.update(
        {
            "HOME": str(state_dir),
            "HERMES_WEBUI_HOST": "127.0.0.1",
            "HERMES_WEBUI_STATE_DIR": str(state_dir / "webui-state"),
            "HERMES_HOME": str(state_dir),
            "HERMES_BASE_HOME": str(state_dir),
            "HERMES_CONFIG_PATH": str(state_dir / "config.yaml"),
            "HERMES_WEBUI_SKIP_ONBOARDING": "1",
            "HERMES_WEBUI_AGENT_DIR": str(agent_dir),
            "HERMES_WEBUI_DEFAULT_WORKSPACE": str(workspace_dir),
            "NO_PROXY": "127.0.0.1,localhost",
            "no_proxy": "127.0.0.1,localhost",
        }
    )

    proc = log = log_path = None
    playwright = browser = None
    try:
        proc, log, log_path, base_url = _start_webui_server(REPO_ROOT, env, ARTIFACT_DIR)
        print(f"[shot:{TAG}] server healthy at {base_url}")

        from playwright.sync_api import sync_playwright

        playwright = sync_playwright().start()
        browser = playwright.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        context = browser.new_context(base_url=base_url, viewport={"width": 1440, "height": 1000})

        # The page pulls xterm/prismjs from cdn.jsdelivr.net; this sandbox cannot
        # reach it and those blocking <script>/<link> tags stall
        # DOMContentLoaded forever. Abort every non-loopback request so the page
        # boots from local assets only — Settings/panels.js needs none of them.
        def _block_external(route):
            url = route.request.url
            if url.startswith("http://127.0.0.1") or url.startswith("http://localhost"):
                route.continue_()
            else:
                route.abort()

        context.route("**/*", _block_external)
        context.add_init_script(INIT_SCRIPT)
        page = context.new_page()

        page.goto(base_url + "/", wait_until="domcontentloaded")
        page.wait_for_timeout(2500)

        # Seed the "previous engine" state through the one-shot allow-listed
        # write: engine=browser, voice='Old Voice'. Refusal stays armed.
        page.evaluate(
            """() => {
              window.__seedWrite('hermes-tts-engine', 'browser');
              window.__seedWrite('hermes-tts-voice', 'Old Voice');
            }"""
        )

        # Open Settings -> Preferences (the Voice fields live there).
        page.evaluate("() => window.switchPanel('settings')")
        page.wait_for_timeout(1500)
        page.evaluate("() => window.switchSettingsSection('preferences')")
        page.wait_for_timeout(1800)

        before = page.evaluate(
            """() => ({
              engine: document.getElementById('settingsTtsEngine')?.value,
              raw: localStorage.getItem('hermes-tts-engine'),
              voices: Array.from(document.getElementById('settingsTtsVoice')?.options||[]).map(o=>o.value),
            })"""
        )
        print("[shot] BEFORE:", json.dumps(before))

        # The refused engine edit: browser -> edge, through the real onchange.
        page.evaluate(
            """() => {
              const sel = document.getElementById('settingsTtsEngine');
              sel.value = 'edge';
              if (typeof sel.onchange === 'function') sel.onchange.call(sel);
              else sel.dispatchEvent(new Event('change', {bubbles:true}));
            }"""
        )
        page.wait_for_timeout(1500)

        after = page.evaluate(
            """() => {
              const sel = document.getElementById('settingsTtsEngine');
              const vs = document.getElementById('settingsTtsVoice');
              const row = sel?.closest('.settings-field');
              const note = row ? row.querySelector('.settings-unapplied-note') : null;
              return {
                engine: sel?.value,
                raw: localStorage.getItem('hermes-tts-engine'),
                voices: Array.from(vs?.options||[]).map(o=>o.value),
                voiceLabels: Array.from(vs?.options||[]).slice(0,6).map(o=>o.textContent),
                noteText: note ? note.textContent : null,
                noteVisible: note ? (note.style.display !== 'none') : false,
                dataUnapplied: sel?.dataset?.unapplied || null,
                refusedWrites: window.__refusedWrites || [],
              };
            }"""
        )
        print("[shot] AFTER:", json.dumps(after))

        # Scroll the engine field into view so selector + voice list + note are
        # all in frame, then shoot the untouched UI.
        page.evaluate(
            """() => {
              const el = document.getElementById('settingsTtsVoice');
              if (el) el.scrollIntoView({block:'center'});
            }"""
        )
        page.wait_for_timeout(600)
        page.screenshot(path=str(SCREENSHOT), full_page=False)
        print(f"[shot] screenshot -> {SCREENSHOT}")

        # A native <select> popup cannot be captured by page.screenshot, so the
        # collapsed shot shows only the selected option. Grow the SAME element
        # into a listbox (size>1) so the catalog itself is visible in a real
        # browser render, then shoot again.
        page.evaluate(
            """() => {
              const vs = document.getElementById('settingsTtsVoice');
              if (!vs) return;
              vs.size = 8;
              vs.style.height = 'auto';
              const el = document.getElementById('settingsTtsEngine');
              if (el) el.scrollIntoView({block:'start'});
            }"""
        )
        page.wait_for_timeout(600)
        expanded = ARTIFACT_DIR / f"{TAG}-voices.png"
        page.screenshot(path=str(expanded), full_page=False)
        print(f"[shot] expanded screenshot -> {expanded}")

        (ARTIFACT_DIR / f"probe-{TAG}.json").write_text(
            json.dumps({"tag": TAG, "before": before, "after": after}, indent=2),
            encoding="utf-8",
        )

        # Report, don't hard-fail: the BEFORE run is EXPECTED to show the stale
        # browser catalog, so "Old Voice present" is a pass there.
        expected_fixed = "Old Voice" not in after["voices"] and "zh-CN-XiaoxiaoNeural" in after["voices"]
        print(f"[shot] fixed-behaviour-observed={expected_fixed}")
        return 0
    finally:
        try:
            if browser:
                browser.close()
        except Exception:
            pass
        try:
            if playwright:
                playwright.stop()
        except Exception:
            pass
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        if log is not None:
            log.close()
        shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
