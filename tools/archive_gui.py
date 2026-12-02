"""Qt editor for the companion profiles in a Setup archive."""
from copy import deepcopy

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout, QLabel,
    QLineEdit, QPushButton, QScrollArea, QTabWidget, QVBoxLayout, QWidget,
)

import er_echo_setup as setup
from item_names import display_name
import profile_archives as archives


STAT_LABELS = ("生命力", "集中力", "耐力", "力气", "灵巧", "智力", "信仰", "感应")
EQUIPMENT_LABELS = {
    0: ("左手武器 1", "Left hand 1"), 1: ("右手武器 1", "Right hand 1"),
    2: ("左手武器 2", "Left hand 2"), 3: ("右手武器 2", "Right hand 2"),
    4: ("左手武器 3", "Left hand 3"), 5: ("右手武器 3", "Right hand 3"),
    6: ("箭 1", "Arrow 1"), 7: ("弩箭 1", "Bolt 1"),
    8: ("箭 2", "Arrow 2"), 9: ("弩箭 2", "Bolt 2"),
    10: ("箭 3", "Arrow 3"), 11: ("弩箭 3", "Bolt 3"),
    12: ("头部", "Head"), 13: ("躯干", "Chest"),
    14: ("手部", "Arms"), 15: ("腿部", "Legs"),
    17: ("护符 1", "Talisman 1"), 18: ("护符 2", "Talisman 2"),
    19: ("护符 3", "Talisman 3"), 20: ("护符 4", "Talisman 4"),
}


class ProfileEditor(QDialog):
    def __init__(self, parent, profile: dict, names: dict | None = None):
        super().__init__(parent)
        self.profile = deepcopy(profile)
        self.names = names or {}
        archives.include_loadout(self.profile)
        self.setWindowTitle(setup.tr("编辑队友", "Edit companion"))
        self.resize(620, 520)
        root = QVBoxLayout(self)
        header = QHBoxLayout()
        header.addWidget(QLabel(setup.tr("名称", "Name")))
        self.name = QLineEdit(profile["name"])
        self.name.setMaxLength(48)
        header.addWidget(self.name, 1)
        self.balance = QLabel()
        header.addWidget(self.balance)
        root.addLayout(header)

        tabs = QTabWidget()
        root.addWidget(tabs, 1)
        stats = QWidget()
        layout = QGridLayout(stats)
        self.stat_values = {}
        self.stat_buttons = {}
        for index, key in enumerate(archives.STATS):
            layout.addWidget(QLabel(setup.tr(STAT_LABELS[index], key.title())), index, 0)
            value = self.stat_values[key] = QLabel()
            layout.addWidget(value, index, 1)
            button = self.stat_buttons[key] = QPushButton("+1")
            button.clicked.connect(lambda checked=False, stat=key: self._level(stat))
            layout.addWidget(button, index, 2)
        self.cost = QLabel()
        layout.addWidget(self.cost, len(archives.STATS), 0, 1, 3)
        layout.setColumnStretch(0, 1)
        layout.setRowStretch(len(archives.STATS) + 1, 1)
        tabs.addTab(stats, setup.tr("属性", "Attributes"))

        gear = self.profile["equipment_param_ids"]
        self.equipment = {}
        grid = self._grid_tab(tabs, setup.tr("装备", "Equipment"))
        for row, (slot, label) in enumerate(EQUIPMENT_LABELS.items()):
            grid.addWidget(QLabel(setup.tr(*label)), row, 0)
            box = self._choice(archives.EQUIPMENT[slot], gear[slot])
            self.equipment[slot] = box
            grid.addWidget(box, row, 1)

        self.spells = []
        magic = profile.get("magic", [])
        grid = self._grid_tab(tabs, setup.tr("法术", "Spells"))
        for slot in range(14):
            grid.addWidget(QLabel(setup.tr(f"记忆槽 {slot + 1}", f"Memory slot {slot + 1}")), slot, 0)
            box = self._choice("spell", magic[slot] if slot < len(magic) else -1)
            self.spells.append(box)
            grid.addWidget(box, slot, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Save).setText(setup.tr("保存", "Save"))
        buttons.button(QDialogButtonBox.Cancel).setText(setup.tr("取消", "Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._refresh()

    def _grid_tab(self, tabs, label):
        content = QWidget()
        grid = QGridLayout(content)
        grid.setColumnStretch(1, 1)
        grid.setAlignment(Qt.AlignmentFlag.AlignTop)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(content)
        tabs.addTab(scroll, label)
        return grid

    def _choice(self, kind, current):
        box = QComboBox()
        box.addItem(setup.tr("空", "Empty"), -1)
        ids = set(self.profile["owned"].get(kind, ()))
        if current >= 0:
            ids.add(current)
        for item in sorted(ids):
            name = display_name(self.names, kind, item)
            box.addItem(f"{name} · {item}" if name else str(item), item)
        box.setCurrentIndex(box.findData(current))
        return box

    def _level(self, key):
        archives.level_up(self.profile, key)
        self._refresh()

    def _refresh(self):
        level = self.profile["level"]
        runes = self.profile.get("runes", 0)
        self.balance.setText(setup.tr(f"等级 {level}   卢恩 {runes:,}",
                                      f"Level {level}   Runes {runes:,}"))
        cost = archives.level_cost(level)
        self.cost.setText(setup.tr(f"升一级需要 {cost:,} 卢恩", f"Next level costs {cost:,} runes")
                          if level < 713 else setup.tr("已达最高等级", "Maximum level"))
        for key, value in self.profile["stats"].items():
            if key in self.stat_values:
                self.stat_values[key].setText(str(value))
                self.stat_buttons[key].setEnabled(value < 99 and level < 713 and runes >= cost)

    def accept(self):
        self.profile["name"] = self.name.text().strip() or self.profile["name"]
        for slot, box in self.equipment.items():
            self.profile["equipment_param_ids"][slot] = box.currentData()
        magic = [box.currentData() for box in self.spells]
        previous = self.profile.get("magic", [])
        if magic != (previous + [-1] * 14)[:14]:
            self.profile["magic"] = magic
            self.profile["manual_magic"] = True
            last = max((index + 1 for index, item in enumerate(magic) if item >= 0), default=0)
            self.profile["unlocked_magic_slots"] = max(
                self.profile.get("unlocked_magic_slots", 0), last)
        super().accept()
