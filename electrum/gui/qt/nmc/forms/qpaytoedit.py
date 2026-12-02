"""Namecoin recipient input widget used in Configure Name dialog (PyQt6)."""

from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QCompleter, QLineEdit

from electrum import bitcoin
from electrum.i18n import _
from electrum.gui.qt.util import MONOSPACE_FONT


class QPayToEdit(QLineEdit):
    """Single-address / contact recipient field for Namecoin transfers."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.win = self._find_main_window(parent)
        self.setFont(QFont(MONOSPACE_FONT))
        self.setPlaceholderText(_("Leave blank to keep in this wallet, or enter a Namecoin address"))

        if self.win is not None and hasattr(self.win, 'contacts'):
            items = [
                f"{label} <{addr}>"
                for addr, (ctype, label) in self.win.contacts.items()
                if ctype == 'address'
            ]
            completer = QCompleter(items, self)
            completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
            completer.setFilterMode(Qt.MatchFlag.MatchContains)
            self.setCompleter(completer)

    @staticmethod
    def _find_main_window(parent):
        curr = parent
        seen = set()
        while curr is not None and id(curr) not in seen:
            seen.add(id(curr))
            if hasattr(curr, 'wallet') and hasattr(curr, 'contacts') and hasattr(curr, 'show_error'):
                return curr
            if hasattr(curr, 'main_window') and curr.main_window is not None:
                curr = curr.main_window
            elif callable(getattr(curr, 'parent', None)):
                curr = curr.parent()
            else:
                curr = getattr(curr, 'parent', None)
        return None

    def toPlainText(self) -> str:
        return self.text()

    def get_transfer_address(self) -> Optional[str]:
        """Return validated destination address, None if blank, or False on invalid input."""
        raw = self.text().strip()
        if not raw:
            return None
        # Support "Label <address>" completion format
        if '<' in raw and raw.endswith('>'):
            candidate = raw.rsplit('<', 1)[1][:-1].strip()
        else:
            candidate = raw
        if bitcoin.is_address(candidate):
            return candidate
        # Look up by contact label
        if self.win is not None and hasattr(self.win, 'contacts'):
            for addr, (ctype, label) in self.win.contacts.items():
                if ctype == 'address' and label.lower() == raw.lower() and bitcoin.is_address(addr):
                    return addr
        if self.win is not None:
            self.win.show_error(_("Invalid Namecoin address: {}").format(raw))
        return False
