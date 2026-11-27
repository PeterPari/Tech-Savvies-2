#!/usr/bin/env python3
"""Retake a client case-study screenshot and put it live.

  python3 tools/update_client_screenshot.py eldunary                   full run
  python3 tools/update_client_screenshot.py grisha --preview out.png   screenshot only, nothing else changes

Clients are listed in CLIENTS below. Full run, from the repo root:
  1. Opens the client's site in headless Chromium (1440x720 viewport at 2x pixel density)
     and saves a PNG screenshot.
  2. Converts it to lossless WebP (cwebp -lossless -exact), so no pixel changes, and writes the
     image in public/assets/img/.
  3. Sets the new width/height (and alt text, where the client's alt is built from the page) on
     every <img> of it, and the date and size in its row of docs/asset-licenses.md, then reruns
     tools/build_markdown.py and tools/check_site.py (must exit 0).
  4. Commits only the files it changed (other uncommitted work stays uncommitted) and pushes;
     Netlify redeploys the live site from the push. Waits until the live image matches.
  5. Restarts the local preview server (python3 -m http.server 8080 --directory public).

Playwright is not a repo dependency: on first run the script makes a venv in
~/.cache/tech-savvies-tools/venv, installs Playwright and Chromium there, and reruns itself with it.
Needs cwebp (brew install webp).
"""
import argparse
import datetime
import hashlib
import html
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SITE = "https://tech-savvies.com"
LICENSES = "docs/asset-licenses.md"
SCRIPT = "tools/update_client_screenshot.py"
VIEWPORT = {"width": 1440, "height": 720}
SCALE = 2
PORT = 8080
VENV = os.path.expanduser("~/.cache/tech-savvies-tools/venv")
SHOT = "(headless Chromium, {w}×{h}, lossless WebP)"

# image: path under public/. pages: HTML files that show it. auto_alt: build the alt text from the
# page's heading and header links (only where the alt doesn't need to describe artwork).
# licenses: (regex, replacement) pairs for the image's row in docs/asset-licenses.md; each regex
# must match exactly once and also match its own replacement, so reruns work.
CLIENTS = {
    "eldunary": {
        "name": "Eldunary",
        "url": "https://eldunary.org/",
        "image": "public/assets/img/eldunary.webp",
        "pages": ["public/showcases/index.html"],
        "color_scheme": "dark",
        "auto_alt": True,
        "licenses": [
            (r"Screenshot of the eldunary\.org home page taken \d{4}-\d{2}-\d{2} \([^)]*\)",
             "Screenshot of the eldunary.org home page taken {today} " + SHOT),
        ],
    },
    "grisha": {
        "name": "Grisha.studio",
        "url": "https://grisha.studio/",
        "image": "public/assets/img/grisha-studio.webp",
        "pages": ["public/index.html", "public/showcases/index.html"],
        "color_scheme": "light",
        "auto_alt": False,  # the alt describes the artwork in the photo; check it by eye
        "licenses": [
            (r"Screenshot by the owner;|Screenshot of the grisha\.studio home page taken "
             r"\d{4}-\d{2}-\d{2} \([^)]*\);",
             "Screenshot of the grisha.studio home page taken {today} " + SHOT + ";"),
            (r"Creation method: (?:owner’s screenshot of a client’s website|screenshot of a "
             r"client’s website \(headless Chromium, retaken \d{4}-\d{2}-\d{2}\))\.",
             "Creation method: screenshot of a client’s website (headless Chromium, retaken {today})."),
        ],
    },
}


def log(msg):
    print(f"[screenshot] {msg}", flush=True)


def run(*cmd, capture=False, check=True, input=None):
    result = subprocess.run(cmd, cwd=ROOT, text=True, input=input,
                            capture_output=capture, check=False)
    if check and result.returncode != 0:
        if capture:
            sys.stderr.write(result.stdout + result.stderr)
        sys.exit(f"[screenshot] failed ({result.returncode}): {' '.join(cmd)}")
    return result.stdout if capture else result


def git(*args, input=None):
    return run("git", *args, capture=True, input=input)


# ---------- Playwright bootstrap (outside the repo) ----------

def ensure_playwright():
    try:
        import playwright  # noqa: F401
        return
    except ImportError:
        pass
    if os.environ.get("SCREENSHOT_BOOTSTRAPPED"):
        sys.exit("[screenshot] Playwright still missing after bootstrap")
    py = os.path.join(VENV, "bin", "python")
    if not os.path.exists(py):
        base = next((shutil.which(p) for p in ("python3.14", "python3.13", "python3.12", "python3")
                     if shutil.which(p)), sys.executable)
        log(f"creating venv at {VENV} with {base}")
        subprocess.run([base, "-m", "venv", VENV], check=True)
        subprocess.run([py, "-m", "pip", "install", "--quiet", "--upgrade", "pip", "playwright"], check=True)
    subprocess.run([py, "-m", "playwright", "install", "chromium"], check=True)
    os.environ["SCREENSHOT_BOOTSTRAPPED"] = "1"
    os.execv(py, [py, os.path.abspath(__file__), *sys.argv[1:]])


# ---------- screenshot ----------

def take_screenshot(client, png_path):
    from playwright.sync_api import sync_playwright
    url = client["url"]
    log(f"opening {url} at {VIEWPORT['width']}x{VIEWPORT['height']} @{SCALE}x")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport=VIEWPORT, device_scale_factor=SCALE,
                                color_scheme=client["color_scheme"], reduced_motion="reduce")
        page.goto(url, wait_until="networkidle", timeout=60000)
        page.evaluate("document.fonts.ready")
        # Let every image decode and any entrance animation settle.
        page.evaluate("""Promise.all([...document.images].map(i => i.complete ? 0 : i.decode().catch(() => 0)))""")
        page.wait_for_timeout(2000)
        page.screenshot(path=png_path, type="png", full_page=False, animations="disabled")
        # Alt text from what the screenshot shows: the main heading and the header links.
        heading = page.evaluate("(document.querySelector('h1')?.innerText || '').replace(/\\s+/g, ' ').trim()")
        links = page.evaluate("""[...document.querySelectorAll('header a, nav a')]
            .map(a => a.innerText.replace(/\\s+/g, ' ').trim()).filter(Boolean)""")
        browser.close()
    alt = None
    if client["auto_alt"]:
        links = list(dict.fromkeys(links))
        alt = f"The {client['name']} home page"
        if heading:
            alt += f", with the heading {heading}"
        if links:
            names = links[0] if len(links) == 1 else ", ".join(links[:-1]) + " and " + links[-1]
            alt += f"{' and' if heading else ', with'} links to {names}"
        log(f"alt text: {alt}")
    w, h = png_size(png_path)
    log(f"screenshot {w}x{h} saved to {png_path}")
    return w, h, alt


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        sys.exit("[screenshot] screenshot is not a PNG")
    return struct.unpack(">II", head[16:24])


def to_lossless_webp(png_path, webp_path):
    if not shutil.which("cwebp"):
        sys.exit("[screenshot] cwebp not found: brew install webp")
    # -lossless keeps every pixel; -exact keeps RGB under transparent pixels too; -z 9 = smallest lossless file.
    run("cwebp", "-quiet", "-lossless", "-exact", "-z", "9", "-metadata", "none", png_path, "-o", webp_path)
    if shutil.which("dwebp"):
        # Round-trip check: decode the WebP and re-encode it with the same settings. The encoder is
        # deterministic, so the bytes match only if the decoded pixels equal the screenshot's pixels.
        with tempfile.TemporaryDirectory() as tmp:
            back, again = os.path.join(tmp, "back.png"), os.path.join(tmp, "again.webp")
            run("dwebp", "-quiet", webp_path, "-o", back)
            run("cwebp", "-quiet", "-lossless", "-exact", "-z", "9", "-metadata", "none", back, "-o", again)
            if sha(again) != sha(webp_path):
                sys.exit("[screenshot] lossless round-trip check failed")
        log("lossless round-trip check passed")
    log(f"lossless WebP written: {webp_path} ({os.path.getsize(webp_path) // 1024} KB)")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


# ---------- page and docs ----------

def update_page(rel, text, src, w, h, alt):
    def repl(m):
        new_alt = html.escape(alt, quote=True) if alt else m.group(2)
        return f'{m.group(1)}width="{w}" height="{h}" alt="{new_alt}"'
    new, n = re.subn(rf'(<img src="{re.escape(src)}" )width="\d+" height="\d+" alt="([^"]*)"', repl, text)
    if n < 1:
        sys.exit(f"[screenshot] no <img src=\"{src}\"> in {rel}")
    return new


def update_licenses(text, client, w, h, today):
    for pattern, template in client["licenses"]:
        text, n = re.subn(pattern, lambda m: template.format(today=today, w=w, h=h), text)
        if n != 1:
            sys.exit(f"[screenshot] expected one match for {pattern!r} in {LICENSES}, found {n}")
    return text


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def write(rel, text):
    with open(os.path.join(ROOT, rel), "w", encoding="utf-8") as f:
        f.write(text)


def dirty(rel):
    return bool(git("status", "--porcelain", "--", rel).strip())


def stage_only_my_change(rel, transform):
    """Apply `transform` to the working copy, and stage the same change on top of the index
    version, so someone else's unstaged edits in this file stay unstaged."""
    write(rel, transform(read(rel)))
    staged = transform(git("show", f":{rel}"))
    blob = git("hash-object", "-w", "--stdin", input=staged).strip()
    git("update-index", "--cacheinfo", f"100644,{blob},{rel}")


def mirror_of(page):
    """public/index.html -> public/index.md, public/showcases/index.html -> public/showcases.md"""
    d = os.path.dirname(page)
    return "public/index.md" if d == "public" else d + ".md"


# ---------- local server ----------

def restart_local_server(image):
    pids = run("lsof", "-t", f"-iTCP:{PORT}", "-sTCP:LISTEN", capture=True, check=False).split()
    for pid in pids:
        log(f"stopping local server pid {pid} on port {PORT}")
        try:
            os.kill(int(pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
    for _ in range(50):
        if not run("lsof", "-t", f"-iTCP:{PORT}", "-sTCP:LISTEN", capture=True, check=False).strip():
            break
        time.sleep(0.1)
    server_py = shutil.which("python3") or sys.executable
    logfile = open(os.path.join(tempfile.gettempdir(), "tech-savvies-preview.log"), "a")
    proc = subprocess.Popen([server_py, "-m", "http.server", str(PORT), "--directory", "public"],
                            cwd=ROOT, stdout=logfile, stderr=logfile, start_new_session=True)
    want = sha(os.path.join(ROOT, image))
    local = f"http://localhost:{PORT}/{image.removeprefix('public/')}"
    for _ in range(50):
        try:
            with urllib.request.urlopen(local, timeout=2) as r:
                if hashlib.sha256(r.read()).hexdigest() == want:
                    log(f"local server restarted (pid {proc.pid}): http://localhost:{PORT}/")
                    return
        except OSError:
            pass
        time.sleep(0.2)
    sys.exit("[screenshot] local server did not come back with the new image")


def wait_for_live(image, timeout=600):
    live = f"{SITE}/{image.removeprefix('public/')}"
    want = sha(os.path.join(ROOT, image))
    log(f"waiting for Netlify to serve the new image at {live}")
    end = time.time() + timeout
    while time.time() < end:
        try:
            req = urllib.request.Request(f"{live}?v={int(time.time())}",
                                         headers={"Cache-Control": "no-cache", "User-Agent": "site-deploy-check"})
            with urllib.request.urlopen(req, timeout=15) as r:
                if hashlib.sha256(r.read()).hexdigest() == want:
                    log("live site is serving the new screenshot")
                    return True
        except OSError:
            pass
        time.sleep(15)
    log("live image not updated yet; check the Netlify deploy log")
    return False


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("client", choices=sorted(CLIENTS))
    ap.add_argument("--preview", metavar="PNG", help="only save the screenshot here; change nothing")
    ap.add_argument("--no-push", action="store_true", help="update files and commit, but don't push")
    args = ap.parse_args()
    client = CLIENTS[args.client]
    image = client["image"]

    ensure_playwright()

    if args.preview:
        take_screenshot(client, os.path.abspath(args.preview))
        return

    os.chdir(ROOT)
    if git("diff", "--cached", "--name-only").strip():
        sys.exit("[screenshot] something is already staged; commit or unstage it first")
    for rel in (image, *client["pages"]):
        if dirty(rel):
            sys.exit(f"[screenshot] {rel} has uncommitted changes; commit or stash them first")

    today = datetime.date.today().isoformat()
    with tempfile.TemporaryDirectory() as tmp:
        png = os.path.join(tmp, "shot.png")
        w, h, alt = take_screenshot(client, png)
        to_lossless_webp(png, os.path.join(ROOT, image))

    src = "/" + image.removeprefix("public/")
    for rel in client["pages"]:
        write(rel, update_page(rel, read(rel), src, w, h, alt))
    git("add", "--", image, *client["pages"])
    stage_only_my_change(LICENSES, lambda t: update_licenses(t, client, w, h, today))

    # Mirrors: stage the ones this change touched, only if they were clean before.
    mirrors = [mirror_of(p) for p in client["pages"]] + ["public/llms.txt", "netlify.toml"]
    clean_before = [m for m in mirrors if not dirty(m)]
    log("rebuilding plain-text mirrors")
    run(sys.executable, "tools/build_markdown.py")
    changed = [m for m in clean_before if dirty(m)]
    if changed:
        git("add", "--", *changed)

    log("running tools/check_site.py")
    run(sys.executable, "tools/check_site.py")

    if dirty(SCRIPT):
        git("add", "--", SCRIPT)

    if not git("diff", "--cached", "--name-only").strip():
        log("nothing changed; the screenshot is identical")
    else:
        msg = (f"Retake the {client['name']} screenshot ({w}×{h}, lossless WebP)\n\n"
               f"Taken {today} from {client['url']} by {SCRIPT}.\n\n"
               "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>\n")
        git("commit", "--quiet", "-F", "-", input=msg)
        log("committed: " + git("log", "-1", "--format=%h %s").strip())
        if not args.no_push:
            branch = git("rev-parse", "--abbrev-ref", "HEAD").strip()
            log(f"pushing {branch}")
            run("git", "push", "origin", branch)
            wait_for_live(image)

    restart_local_server(image)
    log("done")


if __name__ == "__main__":
    main()
