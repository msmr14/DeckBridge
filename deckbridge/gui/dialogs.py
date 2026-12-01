"""Fluent modal dialogs (Cover Selector and Crypto Donation)."""

from __future__ import annotations

import logging
import os

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QPixmap
from PyQt6.QtWidgets import QApplication, QFileDialog, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import (
    CaptionLabel,
    ComboBox,
    LineEdit,
    MessageBoxBase,
    ProgressBar,
    PushButton,
    SimpleCardWidget,
    SubtitleLabel,
    isDarkTheme,
)
from qfluentwidgets import (
    FluentIcon as FIF,
)

from deckbridge.core.i18n import I18NManager, tr
from deckbridge.core.models import CoverVariant
from deckbridge.core.platform_utils import get_resource_path
from deckbridge.gui.theme import make_cropped_thumb
from deckbridge.gui.workers import CoverDownloadWorker, CoverVariantsWorker

logger = logging.getLogger("DeckBridge.GUI.Dialogs")

CRYPTO_WALLETS: list[dict[str, str]] = [
    {
        "id": "usdt_bep20",
        "name": "USDT (BNB Smart Chain / BEP20)",
        "network": "BNB Smart Chain (BSC / BEP20)",
        "symbol": "USDT",
        "address": "0xb9e67030ab0f38d1d88e4eaa605fb2acf0aa0ba3",
        "qr": "donate_usdt_bep20.png",
        "notice_key": "dialog_crypto_notice_bep20",
    },
    {
        "id": "usdt_trc20",
        "name": "USDT (TRON / TRC20)",
        "network": "TRON (TRC20)",
        "symbol": "USDT",
        "address": "TQ4RwzWxs4kD6WXFgJkejRMSeAPsGUTv44",
        "qr": "donate_usdt_trc20.png",
        "notice_key": "dialog_crypto_notice_trc20",
    },
    {
        "id": "usdc_sol",
        "name": "USDC (Solana / SOL)",
        "network": "Solana (SOL)",
        "symbol": "USDC",
        "address": "7SjWhmXyAQ2xVxB3BNuxHk1mQW8P5dg3aXVtr1eyT6qF",
        "qr": "donate_usdc_sol.png",
        "notice_key": "dialog_crypto_notice_sol",
    },
    {
        "id": "ltc",
        "name": "Litecoin (LTC Native)",
        "network": "Litecoin (LTC)",
        "symbol": "LTC",
        "address": "LRBmSE6GuURdMJzTB971BAz4Z8Z9UXnPbF",
        "qr": "donate_ltc.png",
        "notice_key": "dialog_crypto_notice_ltc",
    },
]


class CoverSelectorDialog(MessageBoxBase):
    """Fluent dialog for picking poster artwork asynchronously without freezing the UI."""

    def __init__(
        self,
        clean_name: str,
        game_folder: str = "",
        steam_path: str | None = None,
        sgdb_key: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent=parent)
        self.clean_name = clean_name
        self.game_folder = game_folder
        self.steam_path = steam_path
        self.sgdb_key = sgdb_key
        self.selected_cover_path: str | None = None
        self._candidate_cards: list[tuple[SimpleCardWidget, CoverVariant]] = []
        self._selected_item: CoverVariant | None = None
        self._download_worker: CoverDownloadWorker | None = None
        self._active_workers: set = set()

        self.widget.setMinimumWidth(620)
        self.titleLabel = SubtitleLabel(tr("cover_picker_title", name=clean_name), self.widget)
        self.titleLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.titleLabel)

        self.descLabel = CaptionLabel(tr("cover_picker_desc"), self.widget)
        self.descLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.descLabel)

        self.progress_bar = ProgressBar(self.widget)
        self.progress_bar.setRange(0, 0)
        self.viewLayout.addWidget(self.progress_bar)

        self.lbl_status = CaptionLabel(tr("cover_picker_loading"), self.widget)
        self.lbl_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewLayout.addWidget(self.lbl_status)

        self.variants_container = QWidget(self.widget)
        self.variants_layout = QHBoxLayout(self.variants_container)
        self.variants_layout.setContentsMargins(0, 8, 0, 8)
        self.variants_layout.setSpacing(12)
        self.variants_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.viewLayout.addWidget(self.variants_container)

        btn_row = QHBoxLayout()
        self.btn_browse_local = PushButton(tr("cover_picker_browse_local"), self.widget, FIF.FOLDER)
        self.btn_browse_local.clicked.connect(self._on_browse_local)
        btn_row.addWidget(self.btn_browse_local)
        btn_row.addStretch(1)
        self.viewLayout.addLayout(btn_row)

        self.yesButton.setText(tr("cover_picker_apply"))
        self.yesButton.setEnabled(False)
        self.cancelButton.setText(tr("cover_picker_cancel"))

        lang = I18NManager.instance().get_current_language()
        self.worker = CoverVariantsWorker(
            clean_name=self.clean_name,
            game_folder=self.game_folder,
            sgdb_key=self.sgdb_key,
            lang=lang,
            local_label=tr("cover_source_local"),
        )
        self._track_worker(self.worker)
        self.worker.variants_ready.connect(self._on_variants_ready)
        self.worker.start()

    def _track_worker(self, worker) -> None:
        self._active_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._active_workers.discard(w))
        worker.finished.connect(worker.deleteLater)

    def _stop_workers(self) -> None:
        for worker in list(self._active_workers):
            worker.cancel()
            if worker.isRunning():
                worker.wait(1500)

    def done(self, result: int) -> None:
        self._stop_workers()
        super().done(result)

    def _on_browse_local(self) -> None:
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            tr("title_pick_poster", name=self.clean_name),
            "",
            "Image Files (*.png *.jpg *.jpeg *.webp *.bmp *.ico);;All Files (*.*)",
        )
        if file_path and os.path.isfile(file_path):
            self.selected_cover_path = file_path
            super().accept()

    def _on_variants_ready(self, variants: list[CoverVariant]) -> None:
        self.progress_bar.setVisible(False)
        self.lbl_status.setVisible(False)

        if not variants:
            self.lbl_status.setText(tr("cover_picker_no_variants"))
            self.lbl_status.setVisible(True)
            return

        is_dark = isDarkTheme()
        text_color = "rgba(255, 255, 255, 0.75)" if is_dark else "rgba(0, 0, 0, 0.72)"
        img_bg = "rgba(0, 0, 0, 0.30)" if is_dark else "rgba(0, 0, 0, 0.08)"

        for var in variants[:4]:
            card = SimpleCardWidget(self.variants_container)
            card.setFixedSize(132, 196)
            card.setCursor(Qt.CursorShape.PointingHandCursor)
            c_layout = QVBoxLayout(card)
            c_layout.setContentsMargins(8, 8, 8, 8)
            c_layout.setSpacing(6)
            c_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

            img_lbl = QLabel(card)
            img_lbl.setFixedSize(100, 140)
            img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            img_lbl.setStyleSheet(f"background: {img_bg}; border-radius: 4px;")

            pix: QPixmap | None = None
            if var.is_local:
                pix = QPixmap(var.url)
            elif var.thumb_bytes:
                pix = QPixmap()
                pix.loadFromData(var.thumb_bytes)

            if pix and not pix.isNull():
                img_lbl.setPixmap(make_cropped_thumb(pix, 100, 140))
            else:
                img_lbl.setText("🎮")

            src_lbl = CaptionLabel(var.source, card)
            src_lbl.setWordWrap(True)
            src_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            src_lbl.setStyleSheet(f"font-size: 10px; color: {text_color};")

            c_layout.addWidget(img_lbl, 0, Qt.AlignmentFlag.AlignCenter)
            c_layout.addWidget(src_lbl, 0, Qt.AlignmentFlag.AlignCenter)

            def _on_dbl_click(_e, c: SimpleCardWidget = card, v: CoverVariant = var) -> None:
                self._on_select_card(c, v)
                self.accept()

            card.mousePressEvent = lambda _e, c=card, v=var: self._on_select_card(c, v)
            card.mouseDoubleClickEvent = _on_dbl_click

            self.variants_layout.addWidget(card)
            self._candidate_cards.append((card, var))

        if self._candidate_cards:
            self._on_select_card(self._candidate_cards[0][0], self._candidate_cards[0][1])

    def _on_select_card(self, card: SimpleCardWidget, var: CoverVariant) -> None:
        self._selected_item = var
        self.yesButton.setEnabled(True)
        is_dark = isDarkTheme()
        idle_bg = "rgba(32, 32, 38, 0.78)" if is_dark else "rgba(255, 255, 255, 0.90)"
        idle_border = "rgba(255, 255, 255, 0.08)" if is_dark else "rgba(0, 0, 0, 0.10)"

        for cand_card, _ in self._candidate_cards:
            if cand_card is card:
                cand_card.setStyleSheet(
                    """
                    SimpleCardWidget {
                        background-color: rgba(33, 150, 243, 0.18);
                        border: 2px solid #2196f3;
                        border-radius: 6px;
                    }
                    """
                )
            else:
                cand_card.setStyleSheet(
                    f"""
                    SimpleCardWidget {{
                        background-color: {idle_bg};
                        border: 1px solid {idle_border};
                        border-radius: 6px;
                    }}
                    """
                )

    def accept(self) -> None:
        if self.selected_cover_path:
            super().accept()
            return
        if not self._selected_item:
            return
        if self._selected_item.is_local:
            self.selected_cover_path = self._selected_item.url
            super().accept()
            return

        # Asynchronous non-blocking cover download & PNG normalization
        if self._download_worker and self._download_worker.isRunning():
            return
        self.yesButton.setEnabled(False)
        self.progress_bar.setVisible(True)
        self.lbl_status.setText(tr("cover_picker_loading"))
        self.lbl_status.setVisible(True)

        self._download_worker = CoverDownloadWorker(self._selected_item)
        self._track_worker(self._download_worker)
        self._download_worker.cover_saved.connect(self._on_cover_saved)
        self._download_worker.cover_failed.connect(self._on_cover_failed)
        self._download_worker.start()

    def _on_cover_saved(self, saved_path: str) -> None:
        self.selected_cover_path = saved_path
        self.progress_bar.setVisible(False)
        super().accept()

    def _on_cover_failed(self) -> None:
        self.progress_bar.setVisible(False)
        self.yesButton.setEnabled(True)
        self.lbl_status.setText(tr("cover_picker_download_failed"))
        self.lbl_status.setVisible(True)

    def get_selected_cover_path(self) -> str | None:
        return self.selected_cover_path


class CryptoDonationDialog(MessageBoxBase):
    """Fluent dialog displaying crypto donation wallets and QR codes safely."""

    def __init__(self, parent: QWidget | None = None, default_coin_idx: int = 0) -> None:
        super().__init__(parent=parent)
        self.widget.setMinimumWidth(540)
        self.widget.setMaximumWidth(580)

        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.timeout.connect(
            lambda: self.btn_copy.setText(tr("btn_copy_address"))
        )

        self.titleLabel = SubtitleLabel(tr("dialog_crypto_title"), self.widget)
        self.viewLayout.addWidget(self.titleLabel)

        self.cmb_coin = ComboBox(self.widget)
        for coin in CRYPTO_WALLETS:
            self.cmb_coin.addItem(coin["name"])
        self.viewLayout.addWidget(self.cmb_coin)

        self.descLabel = CaptionLabel("", self.widget)
        self.descLabel.setWordWrap(True)
        self.viewLayout.addWidget(self.descLabel)

        qr_container = QHBoxLayout()
        qr_container.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_qr = QLabel(self.widget)
        self.lbl_qr.setFixedSize(180, 180)
        self.lbl_qr.setStyleSheet("background: white; border-radius: 8px; padding: 4px;")
        self.lbl_qr.setAlignment(Qt.AlignmentFlag.AlignCenter)
        qr_container.addWidget(self.lbl_qr)
        self.viewLayout.addLayout(qr_container)

        addr_row = QHBoxLayout()
        addr_row.setSpacing(8)
        self.txt_addr = LineEdit(self.widget)
        self.txt_addr.setReadOnly(True)
        self.txt_addr.setStyleSheet(
            "font-family: 'Consolas', 'Cascadia Code', 'JetBrains Mono', monospace; font-size: 11.5px;"
        )
        self.btn_copy = PushButton(tr("btn_copy_address"), self.widget, FIF.COPY)
        self.btn_copy.clicked.connect(self._on_copy)

        addr_row.addWidget(self.txt_addr, 1)
        addr_row.addWidget(self.btn_copy)
        self.viewLayout.addLayout(addr_row)

        self.cmb_coin.currentIndexChanged.connect(self._update_coin)
        if 0 <= default_coin_idx < len(CRYPTO_WALLETS):
            self.cmb_coin.setCurrentIndex(default_coin_idx)
        self._update_coin(self.cmb_coin.currentIndex())

        self.yesButton.setText("OK")
        self.cancelButton.hide()

    def _on_copy(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard:
            clipboard.setText(self.txt_addr.text())
        self.btn_copy.setText(tr("badge_copied"))
        self._copy_reset_timer.start(2500)

    def _update_coin(self, idx: int) -> None:
        if not (0 <= idx < len(CRYPTO_WALLETS)):
            return
        coin = CRYPTO_WALLETS[idx]
        self.descLabel.setText(tr(coin["notice_key"]))
        self.txt_addr.setText(coin["address"])
        self.txt_addr.setCursorPosition(0)
        self.txt_addr.setToolTip(coin["address"])
        self.btn_copy.setText(tr("btn_copy_address"))

        qr_path = get_resource_path(os.path.join("Assets", coin["qr"]))
        if qr_path.is_file():
            pix = QPixmap(str(qr_path)).scaled(
                172,
                172,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.lbl_qr.setPixmap(pix)
        else:
            self.lbl_qr.clear()
