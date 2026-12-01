"""GUI application bootstrap, High-DPI setup, and --self-test smoke runner."""

from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from collections.abc import Sequence

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication

from deckbridge.core.platform_utils import get_resource_path, is_windows, setup_logging
from deckbridge.version import APP_NAME, APP_VERSION

logger = logging.getLogger("DeckBridge.GUI.App")

_GLOBAL_QT_APP: QApplication | None = None


def configure_high_dpi() -> None:
    """
    Configures High-DPI rounding policy prior to QApplication creation.
    Avoids forcing AA_UseDesktopOpenGL on Linux (prevents crashes on Wayland/Mesa/SteamOS).
    """
    try:
        if hasattr(Qt, "HighDpiScaleFactorRoundingPolicy"):
            QApplication.setHighDpiScaleFactorRoundingPolicy(
                Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
            )
        if (
            sys.platform == "win32"
            and hasattr(Qt, "ApplicationAttribute")
            and hasattr(Qt.ApplicationAttribute, "AA_ShareOpenGLContexts")
        ):
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts, True)
    except Exception as exc:
        logger.debug("High-DPI configuration notice: %s", exc)


def get_or_create_qapp(argv: Sequence[str] | None = None) -> QApplication:
    """Returns the process-wide QApplication, creating one if needed."""
    global _GLOBAL_QT_APP
    existing: object = QApplication.instance()
    app: QApplication
    if isinstance(existing, QApplication):
        _GLOBAL_QT_APP = existing
        app = existing
    elif _GLOBAL_QT_APP is not None:
        app = _GLOBAL_QT_APP
    else:
        qt_argv = list(argv) if argv is not None else (sys.argv or [APP_NAME])
        _GLOBAL_QT_APP = QApplication(qt_argv)
        app = _GLOBAL_QT_APP

    if os.environ.get("QT_QPA_PLATFORM") == "offscreen":
        app.setQuitOnLastWindowClosed(False)
    return app


def ensure_qfluentwidgets_alive(app: QApplication | None = None) -> None:
    """Ensures QFluentWidgets singletons stay parented to QApplication across test runs."""
    try:
        qt_app = app or QApplication.instance()
        import qfluentwidgets.common.config as qc
        import qfluentwidgets.common.router as qr

        if getattr(qc, "qconfig", None) is not None and qt_app:
            try:
                _ = qc.qconfig.themeChanged
                if not qc.qconfig.parent():
                    qc.qconfig.setParent(qt_app)
            except RuntimeError:
                pass
        if getattr(qr, "qrouter", None) is not None and qt_app:
            try:
                _ = qr.qrouter.emptyChanged
                if not qr.qrouter.parent():
                    qr.qrouter.setParent(qt_app)
            except RuntimeError:
                pass
    except Exception as exc:
        logger.debug("ensure_qfluentwidgets_alive notice: %s", exc)


def run_self_test() -> int:
    """
    Headless binary verification used by CI to validate compiled Linux AppImage,
    Linux Tarball, and Windows PyInstaller builds end-to-end.
    """
    from deckbridge.gui.main_window import MainWindow

    configure_high_dpi()
    app = get_or_create_qapp([APP_NAME])
    ensure_qfluentwidgets_alive(app)

    with tempfile.TemporaryDirectory(prefix="deckbridge_selftest_") as tmpdir:
        cfg_path = os.path.join(tmpdir, "config.json")
        window = MainWindow(config_path=cfg_path, auto_start_scan=False)
        window.show()
        app.processEvents()
        assert window.windowTitle() == APP_NAME
        window.switchTo(window.settings_interface)
        app.processEvents()
        window.switchTo(window.home_interface)
        app.processEvents()
        window.close()
        app.processEvents()

    print(f"{APP_NAME} v{APP_VERSION} self-test passed.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="deckbridge-gui", add_help=True)
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Run headless GUI startup smoke test and exit",
    )
    parser.add_argument("-v", "--verbose", action="store_true", help="Enable debug logging")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    args, qt_args = parser.parse_known_args(argv)

    setup_logging(verbose=args.verbose, log_to_file=not args.self_test)

    if sys.platform == "win32":
        try:
            sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
            sys.stderr.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
        except Exception:
            pass
        try:
            import ctypes

            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                f"DeckBridgeSoftware.DeckBridge.{APP_VERSION}"
            )
        except Exception:
            pass

    if args.self_test:
        return run_self_test()

    configure_high_dpi()
    app = get_or_create_qapp([sys.argv[0], *qt_args] if sys.argv else [APP_NAME, *qt_args])
    ensure_qfluentwidgets_alive(app)
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName(APP_NAME)
    app.setOrganizationName(APP_NAME)

    if not is_windows():
        try:
            app.setDesktopFileName("deckbridge")
        except Exception:
            pass

    icon_names = (
        ("DeckBridge.ico", "deckbridge.png", "DeckBridge_logo.png")
        if is_windows()
        else ("deckbridge.png", "DeckBridge_logo.png", "DeckBridge.ico")
    )
    for ic in icon_names:
        icon_p = get_resource_path(ic)
        if icon_p.is_file():
            app.setWindowIcon(QIcon(str(icon_p)))
            break

    from deckbridge.gui.main_window import MainWindow

    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
