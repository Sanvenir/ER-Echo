"""Qt editor for the companion profiles in a Setup archive."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

from PySide6.QtCore import QSize, QTimer, Qt
from PySide6.QtGui import QFont, QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGridLayout, QHBoxLayout,
    QHeaderView, QLineEdit, QListWidget, QTableWidget, QTableWidgetItem,
    QListWidgetItem, QPushButton, QScrollArea, QSplitter, QStackedWidget,
    QTabBar, QVBoxLayout, QWidget,
)

import er_echo_setup as setup
from item_art import ART_ERRORS
from item_names import description, display_name
import profile_archives as archives
import setup_theme as theme


STAT_LABELS = (
    ("生命力", "Vigor"), ("集中力", "Mind"), ("耐力", "Endurance"), ("力气", "Strength"),
    ("灵巧", "Dexterity"), ("智力", "Intelligence"), ("信仰", "Faith"), ("感应", "Arcane"),
)
EQUIPMENT_LABELS = {
    0: ("左手武器 1", "Left hand 1"), 1: ("右手武器 1", "Right hand 1"),
    2: ("左手武器 2", "Left hand 2"), 3: ("右手武器 2", "Right hand 2"),
    4: ("左手武器 3", "Left hand 3"), 5: ("右手武器 3", "Right hand 3"),
    6: ("箭 1", "Arrow 1"), 7: ("弩箭 1", "Bolt 1"),
    8: ("箭 2", "Arrow 2"), 9: ("弩箭 2", "Bolt 2"),
    10: ("箭 3", "Arrow 3"), 11: ("弩箭 3", "Bolt 3"),
    12: ("头部", "Head"), 13: ("躯干", "Chest"), 14: ("手部", "Arms"), 15: ("腿部", "Legs"),
    17: ("护符 1", "Talisman 1"), 18: ("护符 2", "Talisman 2"),
    19: ("护符 3", "Talisman 3"), 20: ("护符 4", "Talisman 4"),
}
EQUIPMENT_GROUPS = (range(12), range(12, 16), range(17, 21))
ITEM_ROLE = Qt.ItemDataRole.UserRole
ART_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="item-art")


class ImportDialog(QDialog):
    def __init__(self, parent, archive_name: str, options: list[archives.ImportOption]):
        super().__init__(parent)
        self.options = options
        tr = setup.tr
        self.setWindowTitle(tr("导入角色", "Import characters"))
        self.resize(900, min(620, 240 + 42 * len(options)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 16)
        layout.setSpacing(12)
        title = theme.label("Heading", tr(f"导入到「{archive_name}」", f"Import into {archive_name}"))
        title.setWordWrap(True)
        layout.addWidget(title)
        explanation = tr("勾选要添加的角色。已登记的队友不会重复导入。",
                         "Check the characters to add. Existing companions are skipped.")
        if any(option.previous for option in options):
            explanation = tr(
                "勾选要添加的角色。「恢复原队友」保留删除前的成长和装备。「从存档导入」使用游戏存档中的数据。",
                "Check the characters to add. Restore keeps a companion’s previous progress and gear. "
                "Import from save uses the character’s saved data.")
        hint = theme.label("Muted", explanation)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.table = table = QTableWidget(len(options), 6)
        parent.style_table(table)
        table.verticalHeader().setDefaultSectionSize(42)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setHorizontalHeaderLabels([
            tr("角色", "Character"), tr("状态", "Status"), tr("等级", "Level"),
            tr("卢恩", "Runes"), tr("存档与槽位", "Save and slot"), tr("导入方式", "Action")])
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        header.setMinimumSectionSize(70)
        table.horizontalHeaderItem(0).setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        restore = tr("恢复原队友", "Restore")
        fresh = tr("从存档导入", "Import from save")
        header.setSectionResizeMode(5, QHeaderView.Fixed)
        table.setColumnWidth(5, table.fontMetrics().horizontalAdvance(fresh) + 84)
        table.setWordWrap(False)
        for row, option in enumerate(options):
            for column in range(6):
                table.setItem(row, column, QTableWidgetItem())
            table.item(row, 0).setCheckState(Qt.Unchecked)
            table.item(row, 1).setText(tr("已删除", "Deleted") if option.deleted_file else tr("未登记", "New"))
            for column in (2, 3):
                table.item(row, column).setTextAlignment(Qt.AlignCenter)
            source = table.item(row, 4)
            if option.save:
                folder = option.save.parent.name
                if len(folder) > 10:
                    folder = "…" + folder[-8:]
                source.setText(f"{folder} / {option.save.name} · {option.slot}")
                source.setToolTip(str(option.save))
            else:
                source.setText(tr("本地档案", "Local archive"))
            if option.previous and option.profile:
                action = QComboBox()
                action.addItems([restore, fresh])
                action.setAccessibleName(tr(f"{option.character} 的导入方式", f"Action for {option.character}"))
                action.currentIndexChanged.connect(lambda index, r=row: self._show_profile(r, index == 0))
                table.setCellWidget(row, 5, action)
            else:
                table.item(row, 5).setText(restore if option.restore else fresh)
            self._show_profile(row, option.restore)
        layout.addWidget(table, 1)

        footer = QHBoxLayout()
        self.check_all = QCheckBox(tr("全选", "Select all"))
        self.check_all.clicked.connect(self._toggle_all)
        footer.addWidget(self.check_all)
        footer.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        self.confirm = buttons.button(QDialogButtonBox.Ok)
        self.confirm.setObjectName("Primary")
        buttons.button(QDialogButtonBox.Cancel).setText(tr("取消", "Cancel"))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        footer.addWidget(buttons)
        layout.addLayout(footer)
        self._update_selection()
        table.itemChanged.connect(self._update_selection)

    def _show_profile(self, row, restore):
        option = self.options[row]
        option.restore = restore
        profile = option.previous if restore else option.profile
        self.table.item(row, 0).setText(profile["name"])
        self.table.item(row, 0).setToolTip(option.character)
        self.table.item(row, 2).setText(str(profile["level"]))
        self.table.item(row, 3).setText(f"{profile.get('runes', 0):,}")

    def _toggle_all(self, checked):
        self.table.blockSignals(True)
        for row in range(len(self.options)):
            self.table.item(row, 0).setCheckState(Qt.Checked if checked else Qt.Unchecked)
        self.table.blockSignals(False)
        self._update_selection()

    def _update_selection(self):
        self.selected = [option for row, option in enumerate(self.options)
                         if self.table.item(row, 0).checkState() == Qt.Checked]
        count = len(self.selected)
        self.check_all.setTristate(0 < count < len(self.options))
        self.check_all.setCheckState(Qt.Checked if count == len(self.options) else
                                     Qt.PartiallyChecked if count else Qt.Unchecked)
        self.confirm.setEnabled(bool(count))
        self.confirm.setText(setup.tr(f"导入所选（{count}）", f"Import selected ({count})"))


class ProfileEditor(QDialog):
    def __init__(self, parent, profile: dict, texts: dict | None = None, art=None):
        super().__init__(parent)
        self.profile = deepcopy(profile)
        self.texts = texts or {}
        self.art = art
        archives.include_loadout(self.profile)
        self.magic = (list(profile.get("magic", [])) + [-1] * 14)[:14]
        self.visible_slots = []
        self.last_slots = {}
        self.preview_item = None
        self.pending_art = None
        self.art_timer = QTimer(self, interval=90, singleShot=True)
        self.art_timer.timeout.connect(self._load_art)
        self.art_poll = QTimer(self, interval=40)
        self.art_poll.timeout.connect(self._show_art)
        self.finished.connect(self._stop_preview)

        tr = setup.tr
        self.setWindowTitle(tr("编辑队友", "Edit companion"))
        self.resize(1030, 750)
        self.setMinimumSize(780, 580)
        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)
        header = QHBoxLayout()
        header.setSpacing(15)
        header.addWidget(theme.label("Heading", tr("编辑队友", "Edit companion")))
        self.name = QLineEdit(profile["name"])
        self.name.setMaxLength(48)
        self.name.setAccessibleName(tr("队友名称", "Companion name"))
        header.addWidget(self.name, 1)
        self.balance = theme.label("Gold")
        header.addWidget(self.balance)
        help_button = theme.HelpButton(lambda: (
            tr("编辑队友", "Editing a companion"),
            tr("加点消耗这名队友的卢恩，减点会降一级并返还升回该等级所需的卢恩。"
               "更换装备时先选栏位，再从已拥有的物品中选择，"
               "点击「装到此栏」应用。浏览物品时可以查看游戏内的图片和介绍。保存时会保留编辑期间在游戏内新获得的卢恩与物品。",
               "Spend this companion's runes to raise attributes. Lowering an attribute removes one level "
               "and refunds the cost to regain it. To change equipment, select a slot, "
               "choose an owned item and click Equip in this slot. Browse items to see their in-game art "
               "and descriptions. Saving preserves runes and items earned while this editor is open.")))
        help_button.setAccessibleName(tr("队友编辑帮助", "Companion editing help"))
        header.addWidget(help_button)
        root.addLayout(header)

        self.tabs = QTabBar()
        self.tabs.setDocumentMode(True)
        for zh, en in (("属性", "Attributes"), ("武器与弹药", "Weapons and ammo"),
                       ("防具", "Armor"), ("护符", "Talismans"), ("法术", "Spells")):
            self.tabs.addTab(tr(zh, en))
        root.addWidget(self.tabs)
        self.pages = QStackedWidget()
        self.pages.addWidget(self._attributes())
        self.pages.addWidget(self._inventory())
        root.addWidget(self.pages, 1)
        self.tabs.currentChanged.connect(self._switch_category)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        save = buttons.button(QDialogButtonBox.Save)
        save.setText(tr("保存", "Save"))
        save.setObjectName("Primary")
        save.setAutoDefault(False)
        cancel = buttons.button(QDialogButtonBox.Cancel)
        cancel.setText(tr("取消", "Cancel"))
        cancel.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        root.addWidget(buttons)
        self._refresh()

    def _attributes(self):
        content = QWidget()
        columns = QHBoxLayout(content)
        columns.setContentsMargins(0, 0, 0, 0)
        body = QVBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        card = theme.panel()
        body.addWidget(card)
        body.addStretch()
        columns.addLayout(body, 3)
        layout = QGridLayout(card)
        layout.setContentsMargins(16, 13, 16, 13)
        layout.setHorizontalSpacing(20)
        layout.setVerticalSpacing(4)
        self.stat_values = {}
        self.stat_buttons = {}
        self.downgrade_buttons = {}
        for index, key in enumerate(archives.STATS):
            name = setup.tr(*STAT_LABELS[index])
            layout.addWidget(theme.label("", name), index, 0)
            value = self.stat_values[key] = theme.label("Value")
            value.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            layout.addWidget(value, index, 1)
            down = self.downgrade_buttons[key] = QPushButton("−1")
            down.setAutoDefault(False)
            down.setAccessibleName(setup.tr(f"{name} −1", f"Lower {name} by one"))
            down.clicked.connect(lambda checked=False, stat=key: self._level_down(stat))
            layout.addWidget(down, index, 2)
            button = self.stat_buttons[key] = QPushButton("+1")
            button.setAutoDefault(False)
            button.setAccessibleName(setup.tr(f"{name} +1", f"Raise {name} by one"))
            button.clicked.connect(lambda checked=False, stat=key: self._level(stat))
            layout.addWidget(button, index, 3)
        layout.setColumnStretch(0, 1)
        upgrade = theme.panel()
        summary = QVBoxLayout(upgrade)
        summary.setContentsMargins(15, 14, 15, 14)
        summary.addWidget(theme.label("Section", setup.tr("升级消耗", "Level-up cost")))
        self.cost = theme.label("Value")
        self.cost.setWordWrap(True)
        summary.addWidget(self.cost)
        summary.addWidget(theme.label("Section", setup.tr("降级返还", "Level-down refund")))
        self.refund = theme.label("Value")
        self.refund.setWordWrap(True)
        summary.addWidget(self.refund)
        side = QVBoxLayout()
        side.addWidget(upgrade)
        side.addStretch()
        columns.addLayout(side, 2)
        return content

    def _inventory(self):
        tr = setup.tr
        view = QSplitter()
        view.setChildrenCollapsible(False)
        left = theme.panel()
        left.setMinimumWidth(168)
        slots_layout = QVBoxLayout(left)
        slots_layout.addWidget(theme.label("Section", tr("装备栏位", "Loadout slots")))
        self.slots = QListWidget()
        self.slots.setAccessibleName(tr("装备栏位", "Loadout slots"))
        self.slots.setWordWrap(True)
        self.slots.setAlternatingRowColors(True)
        self.slots.currentRowChanged.connect(self._select_slot)
        slots_layout.addWidget(self.slots)
        view.addWidget(left)

        center = theme.panel()
        center.setMinimumWidth(220)
        item_layout = QVBoxLayout(center)
        item_layout.addWidget(theme.label("Section", tr("已拥有", "Owned items")))
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr("搜索物品", "Find an item"))
        self.search.setAccessibleName(self.search.placeholderText())
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._filter_items)
        item_layout.addWidget(self.search)
        self.items = QListWidget()
        self.items.setAccessibleName(tr("可选物品", "Available items"))
        self.items.setAlternatingRowColors(True)
        self.items.currentItemChanged.connect(self._select_item)
        self.items.itemDoubleClicked.connect(self._equip)
        item_layout.addWidget(self.items, 1)
        self.equip = QPushButton()
        self.equip.setObjectName("Primary")
        self.equip.setAutoDefault(False)
        self.equip.clicked.connect(self._equip)
        item_layout.addWidget(self.equip)
        view.addWidget(center)

        right = theme.panel()
        right.setMinimumWidth(285)
        details = QVBoxLayout(right)
        details.setContentsMargins(13, 11, 13, 12)
        details.addWidget(theme.label("Section", tr("物品详情", "Item details")))
        self.artwork = theme.label("Muted")
        self.artwork.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.artwork.setMinimumHeight(133)
        self.artwork.setMaximumHeight(180)
        self.artwork.setStyleSheet(
            "background: qradialgradient(cx: .5, cy: .47, radius: .78,"
            " stop: 0 #3b3627, stop: 1 #1a1b17); border: 1px solid #41392a;")
        details.addWidget(self.artwork, 1)
        self.item_name = theme.label("Section")
        self.item_name.setWordWrap(True)
        details.addWidget(self.item_name)
        rule = theme.panel("Rule")
        details.addWidget(rule)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        self.item_desc = theme.label("")
        self.item_desc.setWordWrap(True)
        self.item_desc.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.item_desc.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        scroll.setWidget(self.item_desc)
        details.addWidget(scroll, 2)
        view.addWidget(right)
        view.setSizes([215, 280, 440])
        view.setStretchFactor(0, 1)
        view.setStretchFactor(1, 2)
        view.setStretchFactor(2, 3)
        return view

    def _switch_category(self, tab):
        self._stop_preview()
        self.pages.setCurrentIndex(int(tab != 0))
        if tab == 0:
            return
        if tab <= len(EQUIPMENT_GROUPS):
            self.visible_slots = [
                (slot, archives.EQUIPMENT[slot], setup.tr(*EQUIPMENT_LABELS[slot]))
                for slot in EQUIPMENT_GROUPS[tab - 1]
            ]
        else:
            self.visible_slots = [(slot, "spell", setup.tr(f"记忆槽 {slot + 1}", f"Memory slot {slot + 1}"))
                                  for slot in range(14)]
        self.slots.blockSignals(True)
        self.slots.clear()
        for slot, kind, label in self.visible_slots:
            row = QListWidgetItem(self._slot_text(slot, kind, label))
            row.setSizeHint(QSize(100, 48))
            self.slots.addItem(row)
        self.slots.blockSignals(False)
        self.slots.setCurrentRow(self.last_slots.get(tab, 0))

    def _current(self, slot, kind):
        return self.magic[slot] if kind == "spell" else self.profile["equipment_param_ids"][slot]

    def _name(self, kind, item):
        if item < 0:
            return setup.tr("空栏", "Empty")
        return display_name(self.texts, kind, item) or setup.tr(f"物品 {item}", f"Item {item}")

    def _slot_text(self, slot, kind, label):
        return f"{label}\n{self._name(kind, self._current(slot, kind))}"

    def _select_slot(self, row):
        if row < 0:
            return
        self.last_slots[self.tabs.currentIndex()] = row
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self._filter_items()

    def _filter_items(self):
        row = self.slots.currentRow()
        if row < 0:
            return
        slot, kind, _ = self.visible_slots[row]
        equipped = self._current(slot, kind)
        ids = {item for item in self.profile["owned"].get(kind, ()) if item >= 0}
        if equipped >= 0:
            ids.add(equipped)
        entries = [(self._name(kind, item), item) for item in ids]
        entries.sort(key=lambda entry: (entry[0].casefold(), entry[1]))
        entries.insert(0, (self._name(kind, -1), -1))
        query = self.search.text().strip().casefold()
        self.items.blockSignals(True)
        self.items.clear()
        selection = None
        for name, item in entries:
            if query and query not in name.casefold() and query not in str(item):
                continue
            option = QListWidgetItem(name)
            option.setData(ITEM_ROLE, item)
            option.setSizeHint(QSize(100, 34))
            if item >= 0:
                option.setToolTip(f"{name} · {item}")
            if item == equipped:
                font = QFont(self.items.font())
                font.setBold(True)
                option.setFont(font)
                selection = option
            self.items.addItem(option)
        self.items.blockSignals(False)
        if selection:
            self.items.setCurrentItem(selection)
        elif self.items.count():
            self.items.setCurrentRow(0)
        else:
            self._select_item(None)

    def _select_item(self, option, _previous=None):
        self._stop_preview()
        row = self.slots.currentRow()
        if row < 0:
            return
        slot, kind, _ = self.visible_slots[row]
        current = self._current(slot, kind)
        item = option.data(ITEM_ROLE) if option else None
        self.equip.setEnabled(item is not None and item != current)
        self.equip.setText(setup.tr("卸下", "Unequip") if item == -1 and current >= 0 else
                           setup.tr("装到此栏", "Equip in this slot") if item != current else
                           setup.tr("当前选择", "Current choice"))
        self.artwork.clear()
        self.item_name.setText(option.text() if option else setup.tr("未找到物品", "No matching items"))
        self.item_name.setToolTip(option.toolTip() if option else "")
        if item is None or item < 0:
            self.item_desc.clear()
            return
        self.item_desc.setText(description(self.texts, kind, item) or
                               setup.tr("无物品介绍", "No item description"))
        if self.art:
            self.preview_item = kind, item
            self.artwork.setText(setup.tr("正在读取图片…", "Loading artwork…"))
            self.art_timer.start()
        else:
            self.artwork.setText(setup.tr("无物品图片", "No item artwork"))

    def _load_art(self):
        self.pending_art = ART_POOL.submit(self.art.image, *self.preview_item)
        self.art_poll.start()

    def _stop_preview(self):
        self.art_timer.stop()
        self.art_poll.stop()
        if self.pending_art:
            self.pending_art.cancel()
            self.pending_art = None

    def _show_art(self):
        if not self.pending_art or not self.pending_art.done():
            return
        try:
            data = self.pending_art.result()
        except ART_ERRORS:
            data = None
        self._stop_preview()
        art = QPixmap()
        if data and art.loadFromData(data, "PNG"):
            self.artwork.setPixmap(art.scaled(176, 128, Qt.AspectRatioMode.KeepAspectRatio,
                                             Qt.TransformationMode.SmoothTransformation))
        else:
            self.artwork.setText(setup.tr("无物品图片", "No item artwork"))

    def _equip(self, *_):
        if not self.equip.isEnabled():
            return
        row = self.slots.currentRow()
        slot, kind, label = self.visible_slots[row]
        item = self.items.currentItem().data(ITEM_ROLE)
        if kind == "spell":
            self.magic[slot] = item
        else:
            self.profile["equipment_param_ids"][slot] = item
        self.slots.item(row).setText(self._slot_text(slot, kind, label))
        self._filter_items()

    def _level(self, key):
        archives.level_up(self.profile, key)
        self._refresh()

    def _level_down(self, key):
        archives.level_down(self.profile, key)
        self._refresh()

    def _refresh(self):
        level = self.profile["level"]
        runes = self.profile.get("runes", 0)
        self.balance.setText(setup.tr(f"等级 {level}   ·   卢恩 {runes:,}",
                                      f"Level {level}   ·   Runes {runes:,}"))
        cost = archives.level_cost(level)
        self.cost.setText(setup.tr(f"{cost:,} 卢恩", f"{cost:,} runes")
                          if level < 713 else setup.tr("已达最高等级", "Maximum level"))
        refund = archives.level_cost(level - 1) if level > 1 else 0
        self.refund.setText(setup.tr(f"{refund:,} 卢恩", f"{refund:,} runes")
                            if refund else setup.tr("已达最低等级", "Minimum level"))
        for key, value in self.profile["stats"].items():
            if key in self.stat_values:
                self.stat_values[key].setText(str(value))
                self.stat_buttons[key].setEnabled(value < 99 and level < 713 and runes >= cost)
                self.downgrade_buttons[key].setEnabled(archives.can_level_down(self.profile, key))

    def accept(self):
        self.profile["name"] = self.name.text().strip() or self.profile["name"]
        previous = self.profile.get("magic", [])
        if self.magic != (previous + [-1] * 14)[:14]:
            self.profile["magic"] = self.magic
            self.profile["manual_magic"] = True
            last = max((index + 1 for index, item in enumerate(self.magic) if item >= 0), default=0)
            self.profile["unlocked_magic_slots"] = max(
                self.profile.get("unlocked_magic_slots", 0), last)
        super().accept()
