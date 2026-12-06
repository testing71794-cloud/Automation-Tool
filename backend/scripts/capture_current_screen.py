from __future__ import annotations

from pathlib import Path

from app.automation.session import SessionRequest, session_manager


def main() -> None:
    out = Path(__file__).resolve().parents[2] / "data" / "artifacts" / "probe"
    out.mkdir(parents=True, exist_ok=True)
    req = SessionRequest(
        platform="android",
        appium_url="http://127.0.0.1:4723",
        udid="ZA222RFQ75",
        app_package="com.caglobal.hp.sprocket",
        app_activity="com.hp.impulse.sprocket.SplashScreen",
    )
    with session_manager.session(req) as driver:
        (out / "screen.png").write_bytes(driver.get_screenshot_as_png())
        src = driver.page_source
        (out / "page_source.xml").write_text(src, encoding="utf-8")
        print("saved", out)
        for token in [
            "Welcome to Sprocket Sense!",
            "AI Editing",
            "Get Started",
            "Sign",
            "Home",
            "content-desc",
        ]:
            print(token, src.lower().count(token.lower()))


if __name__ == "__main__":
    main()
