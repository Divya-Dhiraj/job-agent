"""Build the private phone apps — thin native windows onto your Job Agent (reached through Tailscale).

`jobagent mobile apk` builds output/JobAgent.apk from android/ with the plain Android build tools (no Gradle):
icons from the app's own icon, the Tailscale address baked in, signed with a key kept in data/android/ whose
password lives only in the system keychain.
"""
from __future__ import annotations

import os
import secrets as pysecrets
import shutil
import subprocess
import zipfile
from pathlib import Path

from . import config, remote, secrets

ANDROID = config.ROOT / "android"
BUILD = config.SHARED_DATA_DIR / "android" / "build"
KEYSTORE = config.SHARED_DATA_DIR / "android" / "jobagent.keystore"
ICON_SVG = Path(__file__).parent / "ui" / "static" / "icons" / "icon.svg"
PIP_SVG = Path(__file__).parent / "ui" / "static" / "icons" / "pip.svg"
SDK_CANDIDATES = [os.environ.get("ANDROID_HOME", ""), "/opt/homebrew/share/android-commandlinetools",
                  str(Path.home() / "Library/Android/sdk"), str(Path.home() / "AppData/Local/Android/Sdk")]
JAVA_CANDIDATES = [os.environ.get("JAVA_HOME", ""), "/opt/homebrew/opt/openjdk@17", "/opt/homebrew/opt/openjdk"]
MIN_SDK, TARGET_SDK = 26, 34   # Android 8+; target 34 keeps the system bars outside the page
DENSITIES = {"mdpi": 48, "hdpi": 72, "xhdpi": 96, "xxhdpi": 144, "xxxhdpi": 192}


class BuildError(RuntimeError):
    pass


def _first_dir(cands: list[str], must: str) -> Path:
    for c in cands:
        if c and (Path(c) / must).exists():
            return Path(c)
    raise BuildError(f"couldn't find {must}")


def sdk() -> Path:
    return _first_dir(SDK_CANDIDATES, "platforms")


def java_home() -> Path:
    return _first_dir(JAVA_CANDIDATES, "bin/javac")


def _latest(d: Path) -> Path:
    items = sorted((p for p in d.iterdir() if p.is_dir() and p.name[0].isdigit()),
                   key=lambda p: [int(x) if x.isdigit() else 0 for x in p.name.replace("-", ".").split(".")])
    if not items:
        raise BuildError(f"nothing installed in {d}")
    return items[-1]


def _run(cmd: list, env: dict | None = None) -> str:
    r = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise BuildError(f"{Path(str(cmd[0])).name} failed:\n{(r.stderr or r.stdout)[-2000:]}")
    return r.stdout


def _icons(res: Path) -> None:
    """Launcher icons from the app's icon (legacy sizes) + Pip as the adaptive-icon foreground."""
    from playwright.sync_api import sync_playwright
    icon, fg = ICON_SVG.read_text(), PIP_SVG.read_text()
    with sync_playwright() as p:
        b = p.chromium.launch()
        def shot(svg: str, size: int, out: Path, pad: float = 0.0, transparent: bool = False) -> None:
            out.parent.mkdir(parents=True, exist_ok=True)
            inner = int(size * (1 - 2 * pad))
            pg = b.new_page(viewport={"width": size, "height": size})
            pg.set_content(f"<html><body style='margin:0;background:transparent;display:grid;place-items:center;"
                           f"width:{size}px;height:{size}px'>{svg.replace('<svg ', f'<svg width={inner} height={inner} ', 1)}</body></html>")
            pg.screenshot(path=str(out), omit_background=transparent)
            pg.close()
        for dens, px in DENSITIES.items():
            shot(icon, px, res / f"mipmap-{dens}" / "ic_launcher.png")
            # adaptive foreground: 108dp canvas, art inside the 66dp safe zone
            shot(fg, int(px * 108 / 48), res / f"mipmap-{dens}" / "ic_launcher_fg.png", pad=0.24, transparent=True)
        b.close()


def _keystore(env: dict, keytool: Path) -> str:
    pw = secrets.get("android_keystore_password")
    if KEYSTORE.exists() and pw:
        return pw
    if KEYSTORE.exists():
        raise BuildError(f"{KEYSTORE} exists but its password isn't in the Keychain")
    pw = pysecrets.token_urlsafe(24)
    KEYSTORE.parent.mkdir(parents=True, exist_ok=True)
    _run([keytool, "-genkeypair", "-keystore", KEYSTORE, "-alias", "jobagent", "-keyalg", "RSA", "-keysize", "3072",
          "-validity", "10000", "-storepass:env", "KS_PASS", "-keypass:env", "KS_PASS", "-dname", "CN=Job Agent"],
         env={**env, "KS_PASS": pw})
    secrets.put("android_keystore_password", pw)
    return pw


def build_apk(version_code: int | None = None, version_name: str = "1.0", shared: bool = False) -> Path:
    """Your own app (your Tailscale address built in), or shared=True: one app for anyone — it asks for the
    address on first start (published on GitHub Releases so nobody needs the Android build tools)."""
    url = "" if shared else remote.url()
    if not url and not shared:
        raise BuildError("Remote access is off — run `jobagent remote setup` first (the app opens your Tailscale address), "
                         "or download the shared app from the GitHub releases page.")
    sdk_dir, jhome = sdk(), java_home()
    bt = _latest(sdk_dir / "build-tools")
    platform = sorted((sdk_dir / "platforms").iterdir())[-1] / "android.jar"
    env = {**os.environ, "JAVA_HOME": str(jhome), "PATH": f"{jhome / 'bin'}:{os.environ.get('PATH', '')}"}
    if BUILD.exists():
        shutil.rmtree(BUILD)
    res, gen, classes, dex = BUILD / "res", BUILD / "gen", BUILD / "classes", BUILD / "dex"
    for d in (gen, classes, dex):
        d.mkdir(parents=True)
    shutil.copytree(ANDROID / "res", res)
    (res / "values" / "strings.xml").write_text(
        f'<?xml version="1.0" encoding="utf-8"?>\n<resources><string name="app_url" translatable="false">{url + "/#home" if url else ""}</string></resources>\n')
    _icons(res)

    version_code = version_code or int(__import__("time").time() // 60)   # always newer, so updates install over it
    _run([bt / "aapt2", "compile", "--dir", res, "-o", BUILD / "res.zip"], env)
    _run([bt / "aapt2", "link", "-o", BUILD / "base.apk", "-I", platform, "--manifest", ANDROID / "AndroidManifest.xml",
          "--java", gen, "-A", ANDROID / "assets", "--min-sdk-version", MIN_SDK, "--target-sdk-version", TARGET_SDK,
          "--version-code", version_code, "--version-name", version_name, BUILD / "res.zip"], env)
    sources = [str(p) for p in (ANDROID / "src").rglob("*.java")] + [str(p) for p in gen.rglob("*.java")]
    _run([jhome / "bin" / "javac", "--release", "8", "-classpath", platform, "-d", classes, "-Xlint:-options", *sources], env)
    _run([bt / "d8", "--release", "--lib", platform, "--min-api", MIN_SDK, "--output", dex,
          *[str(p) for p in classes.rglob("*.class")]], env)
    with zipfile.ZipFile(BUILD / "base.apk", "a") as z:
        z.write(dex / "classes.dex", "classes.dex")
    _run([bt / "zipalign", "-p", "-f", "4", BUILD / "base.apk", BUILD / "aligned.apk"], env)
    pw = _keystore(env, jhome / "bin" / "keytool")
    out = config.SHARED_OUTPUT_DIR / ("JobAgent-android.apk" if shared else "JobAgent.apk")
    out.parent.mkdir(parents=True, exist_ok=True)
    _run([bt / "apksigner", "sign", "--ks", KEYSTORE, "--ks-pass", "env:KS_PASS", "--ks-key-alias", "jobagent",
          "--out", out, BUILD / "aligned.apk"], {**env, "KS_PASS": pw})
    _run([bt / "apksigner", "verify", out], env)
    return out


# ---------------------------------------------------------------- iPhone

IOS = config.ROOT / "ios"
IOS_BUILD = config.SHARED_DATA_DIR / "ios" / "build"
IOS_MIN = "16.0"
BUNDLE_ID = "local.jobagent.app"


def build_ios(target: str = "simulator") -> Path:
    """Build JobAgent.app with swiftc + actool. target='simulator' needs no Apple ID (ad-hoc signed)."""
    import plistlib
    import time
    if target != "simulator":
        raise BuildError("Only simulator builds for now — a phone build needs your Apple ID in Xcode.")
    url = remote.url()
    if not url:
        raise BuildError("Remote access is off — run `jobagent remote setup` first.")
    sdk_name, triple = "iphonesimulator", f"arm64-apple-ios{IOS_MIN}-simulator"
    if IOS_BUILD.exists():
        shutil.rmtree(IOS_BUILD)
    app = IOS_BUILD / "JobAgent.app"
    app.mkdir(parents=True)
    _run(["xcrun", "--sdk", sdk_name, "swiftc", "-target", triple, "-O",
          IOS / "main.swift", "-o", app / "JobAgent", "-framework", "UIKit", "-framework", "WebKit",
          "-framework", "SafariServices"])
    partial = IOS_BUILD / "assets.plist"
    _run(["xcrun", "actool", IOS / "Assets.xcassets", "--compile", app, "--platform", sdk_name,
          "--minimum-deployment-target", IOS_MIN, "--app-icon", "AppIcon", "--output-partial-info-plist", partial,
          "--target-device", "iphone", "--target-device", "ipad"])
    info = {
        "CFBundleIdentifier": BUNDLE_ID, "CFBundleExecutable": "JobAgent", "CFBundleName": "Job Agent",
        "CFBundleDisplayName": "Job Agent", "CFBundlePackageType": "APPL", "CFBundleShortVersionString": "1.0",
        "CFBundleVersion": str(int(time.time() // 60)), "CFBundleInfoDictionaryVersion": "6.0",
        "MinimumOSVersion": IOS_MIN, "LSRequiresIPhoneOS": True, "UIDeviceFamily": [1, 2],
        "UIRequiredDeviceCapabilities": ["arm64"], "UILaunchScreen": {"UIColorName": "LaunchBackground"},
        "NSCameraUsageDescription": "Take a photo of a certificate or document to attach to your applications.",
        "NSPhotoLibraryUsageDescription": "Pick a photo of a document to attach to your applications.",
        "UIUserInterfaceStyle": "Automatic",
        "UISupportedInterfaceOrientations": ["UIInterfaceOrientationPortrait"],
        "UISupportedInterfaceOrientations~ipad": ["UIInterfaceOrientationPortrait", "UIInterfaceOrientationLandscapeLeft",
                                                  "UIInterfaceOrientationLandscapeRight", "UIInterfaceOrientationPortraitUpsideDown"],
        "CFBundleSupportedPlatforms": ["iPhoneSimulator"], "DTPlatformName": sdk_name,
        "JobAgentURL": f"{url}/#home",
        **plistlib.loads(partial.read_bytes()),
    }
    (app / "Info.plist").write_bytes(plistlib.dumps(info))
    shutil.copy(IOS / "offline.html", app / "offline.html")
    _run(["codesign", "--force", "--sign", "-", "--timestamp=none", app])
    return app
