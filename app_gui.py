"""
明日方舟·卫戍协议 自动化可视化控制台（基于 Tkinter，零额外依赖）

功能：
  - 自由勾选要买卖的叠层干员，支持在界面上随时新增/删除自定义干员
  - 自由开关“诗怀雅赚钱”与“购买道具（如随身身份牌）拖给指定干员（如卡涅利安）”
  - 支持“同屏全买（优先诗怀雅）”与“诗怀雅和道具严格交替”两种策略
  - 实时显示各目标统计与彩色日志，配置自动持久化至 gui_config.json
"""

import json
import os
import queue
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Any, Dict, List, Optional, Tuple

import automation_core as core


CONFIG_FILENAME = "gui_config.json"

DEFAULT_OPERATORS = [
    {"name": "摆渡人", "stem": "baiduren", "enabled": True, "builtin": True},
    {"name": "拜松", "stem": "baisong", "enabled": True, "builtin": True},
    {"name": "灰喉", "stem": "huihou", "enabled": True, "builtin": True},
]

DEFAULT_ITEMS = [
    {"name": "随身身份牌", "stem": "shenfenpai", "builtin": True},
]

DEFAULT_TARGETS = [
    {"name": "卡涅利安", "stem": "kanielian", "builtin": True},
]


def _file_exists_any(base_dir: str, filename: str) -> bool:
    return (
        os.path.exists(os.path.join(base_dir, "local_images", filename))
        or os.path.exists(os.path.join(base_dir, filename))
    )


def _format_item_label(name: str, stem: str) -> str:
    return f"{name} ({stem})"


def _default_config_dict() -> Dict[str, Any]:
    return {
        "enable_shihuaiya": True,
        "operators": [dict(x) for x in DEFAULT_OPERATORS],
        "enable_item": False,
        "items": [dict(x) for x in DEFAULT_ITEMS],
        "selected_item_stem": "shenfenpai",
        "targets": [dict(x) for x in DEFAULT_TARGETS],
        "selected_target_stem": "kanielian",
        "strategy_mode": "combo",
        "first_kind": "item",
        "drop_ratio_x": 0.50,
        "drop_ratio_y": 0.68,
        "cycles": 0,
        "max_refresh": 200,
        "new_tpl_scale_mode": "auto",
        "minimize_on_run": True,
    }


def load_gui_config(base_dir: str) -> Dict[str, Any]:
    """加载持久化配置，文件缺失或字段不完整时自动回退默认值"""
    cfg = _default_config_dict()
    path = os.path.join(base_dir, CONFIG_FILENAME)
    if not os.path.exists(path):
        return cfg
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return cfg
        for k, v in raw.items():
            if k in cfg and v is not None:
                cfg[k] = v
        # 确保列表字段始终为合法字典列表
        for lk in ("operators", "items", "targets"):
            if not isinstance(cfg[lk], list) or not cfg[lk]:
                cfg[lk] = _default_config_dict()[lk]
    except Exception:
        return _default_config_dict()
    return cfg


def save_gui_config(base_dir: str, data: Dict[str, Any]) -> None:
    path = os.path.join(base_dir, CONFIG_FILENAME)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class AddEntryDialog(tk.Toplevel):
    """通用新增配置弹窗（用于添加干员 / 道具 / 目标角色模型）"""

    def __init__(
        self,
        parent: tk.Tk,
        base_dir: str,
        title: str,
        name_label: str,
        require_pair: bool,
        pair_hint: str,
    ) -> None:
        super().__init__(parent)
        self.base_dir = base_dir
        self.require_pair = require_pair
        self.result: Optional[Tuple[str, str]] = None

        self.title(title)
        self.resizable(False, False)
        self.configure(bg="#F4F6F9")
        self.transient(parent)
        self.grab_set()

        frame = tk.Frame(self, bg="#F4F6F9", padx=18, pady=16)
        frame.pack(fill="both", expand=True)

        tk.Label(frame, text=name_label, bg="#F4F6F9", fg="#1F2937", font=("Microsoft YaHei UI", 10)).grid(
            row=0, column=0, sticky="w", pady=(0, 8)
        )
        self.name_var = tk.StringVar()
        name_entry = ttk.Entry(frame, textvariable=self.name_var, width=28)
        name_entry.grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, 8), padx=(8, 0))

        tk.Label(frame, text="图片文件前缀：", bg="#F4F6F9", fg="#1F2937", font=("Microsoft YaHei UI", 10)).grid(
            row=1, column=0, sticky="w", pady=(0, 6)
        )
        self.stem_var = tk.StringVar()
        ttk.Entry(frame, textvariable=self.stem_var, width=20).grid(
            row=1, column=1, sticky="ew", pady=(0, 6), padx=(8, 6)
        )
        ttk.Button(frame, text="浏览...", command=self._browse_png, width=8).grid(row=1, column=2, pady=(0, 6))

        tk.Label(
            frame,
            text=pair_hint,
            bg="#F4F6F9",
            fg="#6B7280",
            font=("Microsoft YaHei UI", 8),
            justify="left",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(2, 12))

        btn_bar = tk.Frame(frame, bg="#F4F6F9")
        btn_bar.grid(row=3, column=0, columnspan=3, sticky="e")
        ttk.Button(btn_bar, text="取消", command=self.destroy, width=9).pack(side="right", padx=(8, 0))
        ttk.Button(btn_bar, text="确认添加", command=self._confirm, width=10).pack(side="right")

        name_entry.focus_set()
        self.bind("<Return>", lambda _e: self._confirm())
        self.bind("<Escape>", lambda _e: self.destroy())
        self._center_on_parent(parent)

    def _center_on_parent(self, parent: tk.Tk) -> None:
        self.update_idletasks()
        pw, ph = parent.winfo_width(), parent.winfo_height()
        px, py = parent.winfo_rootx(), parent.winfo_rooty()
        w, h = self.winfo_width(), self.winfo_height()
        x = px + max(0, (pw - w) // 2)
        y = py + max(0, (ph - h) // 2)
        self.geometry(f"+{x}+{y}")

    def _browse_png(self) -> None:
        path = filedialog.askopenfilename(
            parent=self,
            title="选择对应的 .png 图片（优先选择整卡/模型图）",
            initialdir=self.base_dir,
            filetypes=[("PNG 图片", "*.png")],
        )
        if not path:
            return
        stem = os.path.splitext(os.path.basename(path))[0]
        # 若用户误选了 xxx1.png，自动去除末尾的 1 以便同时配对整卡
        if self.require_pair and stem.endswith("1") and _file_exists_any(self.base_dir, f"{stem[:-1]}.png"):
            stem = stem[:-1]
        self.stem_var.set(stem)
        if not self.name_var.get().strip():
            self.name_var.set(stem)

    def _confirm(self) -> None:
        name = self.name_var.get().strip()
        stem = self.stem_var.get().strip()
        if not name or not stem:
            messagebox.showwarning("提示", "名称与图片前缀均不能为空！", parent=self)
            return
        if not _file_exists_any(self.base_dir, f"{stem}.png"):
            messagebox.showerror(
                "缺少图片",
                f"在项目根目录或 local_images/ 中未找到 {stem}.png！\n请先放入图片后再添加。",
                parent=self,
            )
            return
        if self.require_pair and not _file_exists_any(self.base_dir, f"{stem}1.png"):
            messagebox.showerror(
                "缺少配对小图",
                f"已找到 {stem}.png，但未找到对应的 {stem}1.png！\n请补充后再添加。",
                parent=self,
            )
            return
        self.result = (name, stem)
        self.destroy()


class AutomationGUI:
    """卫戍协议自动化主界面"""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.cfg = load_gui_config(base_dir)
        self.msg_queue: "queue.Queue[Tuple[str, Any]]" = queue.Queue()
        self.worker: Optional[threading.Thread] = None
        self.stop_ctrl: Optional[core.StopController] = None
        self.is_running = False
        self._is_automating = False
        self._run_start_mono: Optional[float] = None
        self._last_elapsed_sec: float = 0.0
        self._last_counts: Dict[str, int] = {}
        self._last_bought: int = 0
        self._last_refreshes: int = 0
        self._last_avg_map: Dict[str, float] = {}
        self._did_minimize = False

        # 数据列表（含动态新增项）
        self.operators: List[Dict[str, Any]] = list(self.cfg["operators"])
        self.items: List[Dict[str, Any]] = list(self.cfg["items"])
        self.targets: List[Dict[str, Any]] = list(self.cfg["targets"])
        self.op_vars: List[tk.BooleanVar] = []
        self.op_row_widgets: List[tk.Widget] = []
        self._selected_op_idx: Optional[int] = None

        self.root = tk.Tk()
        self._apply_dpi_scaling()
        self.root.title("明日方舟·卫戍协议 自动化控制台")
        self.root.geometry("980x730")
        self.root.minsize(880, 640)
        self.root.configure(bg="#F4F6F9")

        self._init_styles()
        self._init_vars()
        self._build_ui()
        self._refresh_operator_list()
        self._refresh_item_target_combos()
        self._update_strategy_state()
        self._reset_stats_preview()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(80, self._poll_queue)

    def _apply_dpi_scaling(self) -> None:
        try:
            dpi = self.root.winfo_fpixels("1i")
            # 防止在高 DPI 下文字过度放大或模糊
            if dpi > 96:
                self.root.tk.call("tk", "scaling", dpi / 72.0)
        except Exception:
            pass

    def _init_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure("TCombobox", padding=4)
        style.configure("TEntry", padding=4)
        style.configure("Action.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(14, 7))
        style.configure("Primary.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(18, 7),
                        background="#2563EB", foreground="#FFFFFF")
        style.map("Primary.TButton", background=[("active", "#1D4ED8"), ("disabled", "#93C5FD")])
        style.configure("Danger.TButton", font=("Microsoft YaHei UI", 10, "bold"), padding=(14, 7),
                        background="#DC2626", foreground="#FFFFFF")
        style.map("Danger.TButton", background=[("active", "#B91C1C"), ("disabled", "#FCA5A5")])
        style.configure("Tool.TButton", font=("Microsoft YaHei UI", 9), padding=(10, 5))

    def _init_vars(self) -> None:
        self.enable_sh_var = tk.BooleanVar(value=bool(self.cfg["enable_shihuaiya"]))
        self.enable_item_var = tk.BooleanVar(value=bool(self.cfg["enable_item"]))
        self.strategy_var = tk.StringVar(value=str(self.cfg["strategy_mode"]))
        self.first_kind_var = tk.StringVar(value=str(self.cfg["first_kind"]))
        self.drop_x_var = tk.StringVar(value=f"{float(self.cfg['drop_ratio_x']):.2f}")
        self.drop_y_var = tk.StringVar(value=f"{float(self.cfg['drop_ratio_y']):.2f}")
        self.cycles_var = tk.StringVar(value=str(int(self.cfg["cycles"])))
        self.max_refresh_var = tk.StringVar(value=str(int(self.cfg["max_refresh"])))
        self.scale_mode_var = tk.StringVar(value=str(self.cfg["new_tpl_scale_mode"]))
        self.minimize_var = tk.BooleanVar(value=bool(self.cfg["minimize_on_run"]))
        self.selected_item_label_var = tk.StringVar()
        self.selected_target_label_var = tk.StringVar()

    def _create_card_pair(self, parent: tk.Widget, title: str, subtitle: str = "") -> Tuple[tk.Frame, tk.Frame]:
        outer = tk.Frame(parent, bg="#FFFFFF", highlightbackground="#DCE2EA", highlightthickness=1)
        hdr = tk.Frame(outer, bg="#FFFFFF", padx=12, pady=7)
        hdr.pack(fill="x")
        tk.Label(hdr, text=title, bg="#FFFFFF", fg="#111827", font=("Microsoft YaHei UI", 10, "bold")).pack(side="left")
        if subtitle:
            tk.Label(hdr, text=subtitle, bg="#FFFFFF", fg="#6B7280", font=("Microsoft YaHei UI", 8)).pack(side="right")
        tk.Frame(outer, bg="#EEF2F6", height=1).pack(fill="x")
        body = tk.Frame(outer, bg="#FFFFFF", padx=12, pady=9)
        body.pack(fill="both", expand=True)
        return outer, body

    def _build_ui(self) -> None:
        # ---------- 顶部 Header ----------
        header = tk.Frame(self.root, bg="#1E293B", padx=18, pady=11)
        header.pack(fill="x")

        title_box = tk.Frame(header, bg="#1E293B")
        title_box.pack(side="left")
        tk.Label(
            title_box, text="卫戍协议自动化控制台", bg="#1E293B", fg="#FFFFFF",
            font=("Microsoft YaHei UI", 14, "bold"),
        ).pack(anchor="w")
        tk.Label(
            title_box, text="自由勾选买卖干员 · 诗怀雅赚钱 · 道具自动拖拽至指定目标",
            bg="#1E293B", fg="#94A3B8", font=("Microsoft YaHei UI", 9),
        ).pack(anchor="w")

        self.status_badge = tk.Label(
            header, text="● 待机中", bg="#334155", fg="#E2E8F0",
            font=("Microsoft YaHei UI", 9, "bold"), padx=12, pady=5,
        )
        self.status_badge.pack(side="right")

        # ---------- 主体双栏 ----------
        main = tk.Frame(self.root, bg="#F4F6F9", padx=14, pady=12)
        main.pack(fill="both", expand=True)

        left_col = tk.Frame(main, bg="#F4F6F9", width=435)
        left_col.pack(side="left", fill="y", padx=(0, 12))
        left_col.pack_propagate(False)

        right_col = tk.Frame(main, bg="#F4F6F9")
        right_col.pack(side="left", fill="both", expand=True)

        # ---- 卡片 1：诗怀雅赚钱 ----
        c_sh, b_sh = self._create_card_pair(left_col, "1. 诗怀雅赚钱", "金币 2 合 1 自动使用")
        c_sh.pack(fill="x", pady=(0, 9))
        tk.Checkbutton(
            b_sh, text="边刷边买卖【诗怀雅】赚钱（买入 → 拖光金币 → 出售）",
            variable=self.enable_sh_var, command=self._on_config_changed,
            bg="#FFFFFF", activebackground="#FFFFFF", fg="#111827",
            font=("Microsoft YaHei UI", 9, "bold"), anchor="w",
        ).pack(fill="x")

        # ---- 卡片 2：买卖干员（叠层） ----
        c_op, b_op = self._create_card_pair(left_col, "2. 买卖干员（叠层）", "成对图片: 前缀.png / 前缀1.png")
        c_op.pack(fill="x", pady=(0, 9))

        list_wrap = tk.Frame(b_op, bg="#F9FAFB", highlightbackground="#E5E7EB", highlightthickness=1, height=132)
        list_wrap.pack(fill="x")
        list_wrap.pack_propagate(False)

        self.op_canvas = tk.Canvas(list_wrap, bg="#F9FAFB", highlightthickness=0, bd=0)
        op_scroll = ttk.Scrollbar(list_wrap, orient="vertical", command=self.op_canvas.yview)
        self.op_inner = tk.Frame(self.op_canvas, bg="#F9FAFB")
        self.op_inner.bind(
            "<Configure>",
            lambda _e: self.op_canvas.configure(scrollregion=self.op_canvas.bbox("all")),
        )
        self.op_canvas.create_window((0, 0), window=self.op_inner, anchor="nw")
        self.op_canvas.configure(yscrollcommand=op_scroll.set)
        self.op_canvas.pack(side="left", fill="both", expand=True)
        op_scroll.pack(side="right", fill="y")
        self.op_canvas.bind(
            "<MouseWheel>",
            lambda e: self.op_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"),
        )

        op_btns = tk.Frame(b_op, bg="#FFFFFF")
        op_btns.pack(fill="x", pady=(8, 0))
        ttk.Button(op_btns, text="全选", style="Tool.TButton", command=lambda: self._set_all_ops(True), width=6).pack(side="left")
        ttk.Button(op_btns, text="全不选", style="Tool.TButton", command=lambda: self._set_all_ops(False), width=7).pack(side="left", padx=(4, 0))
        ttk.Button(op_btns, text="删除自定义", style="Tool.TButton", command=self._delete_selected_op).pack(side="right")
        ttk.Button(op_btns, text="＋ 添加干员", style="Tool.TButton", command=self._add_operator).pack(side="right", padx=(0, 4))

        # ---- 卡片 3：道具购买并使用 ----
        c_it, b_it = self._create_card_pair(left_col, "3. 购买道具并使用", "拖至目标角色模型")
        c_it.pack(fill="x", pady=(0, 9))

        tk.Checkbutton(
            b_it, text="启用购买道具并拖动使用到指定干员上",
            variable=self.enable_item_var, command=self._on_config_changed,
            bg="#FFFFFF", activebackground="#FFFFFF", fg="#111827",
            font=("Microsoft YaHei UI", 9, "bold"), anchor="w",
        ).pack(fill="x", pady=(0, 6))

        grid_it = tk.Frame(b_it, bg="#FFFFFF")
        grid_it.pack(fill="x")
        grid_it.columnconfigure(1, weight=1)

        tk.Label(grid_it, text="道具：", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w", pady=3)
        self.item_combo = ttk.Combobox(grid_it, textvariable=self.selected_item_label_var, state="readonly")
        self.item_combo.grid(row=0, column=1, sticky="ew", padx=(4, 4), pady=3)
        self.item_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_config_changed())
        ttk.Button(grid_it, text="＋", width=3, command=self._add_item).grid(row=0, column=2, pady=3)

        tk.Label(grid_it, text="目标：", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).grid(row=1, column=0, sticky="w", pady=3)
        self.target_combo = ttk.Combobox(grid_it, textvariable=self.selected_target_label_var, state="readonly")
        self.target_combo.grid(row=1, column=1, sticky="ew", padx=(4, 4), pady=3)
        self.target_combo.bind("<<ComboboxSelected>>", lambda _e: self._on_config_changed())
        ttk.Button(grid_it, text="＋", width=3, command=self._add_target).grid(row=1, column=2, pady=3)

        drop_row = tk.Frame(b_it, bg="#FFFFFF")
        drop_row.pack(fill="x", pady=(6, 0))
        tk.Label(drop_row, text="模型落点比例  X:", bg="#FFFFFF", fg="#4B5563", font=("Microsoft YaHei UI", 9)).pack(side="left")
        ttk.Entry(drop_row, textvariable=self.drop_x_var, width=6).pack(side="left", padx=(4, 10))
        tk.Label(drop_row, text="Y:", bg="#FFFFFF", fg="#4B5563", font=("Microsoft YaHei UI", 9)).pack(side="left")
        ttk.Entry(drop_row, textvariable=self.drop_y_var, width=6).pack(side="left", padx=(4, 8))
        tk.Label(drop_row, text="(0.50, 0.68 = 中间偏下)", bg="#FFFFFF", fg="#9CA3AF", font=("Microsoft YaHei UI", 8)).pack(side="left")

        # ---- 卡片 4：运行策略与参数 ----
        c_st, b_st = self._create_card_pair(left_col, "4. 运行策略与参数")
        c_st.pack(fill="both", expand=True)

        strat_row = tk.Frame(b_st, bg="#FFFFFF")
        strat_row.pack(fill="x", pady=(0, 6))
        tk.Label(strat_row, text="配合模式：", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.rb_combo = tk.Radiobutton(
            strat_row, text="同屏全买（优先诗怀雅）", variable=self.strategy_var, value="combo",
            command=self._on_config_changed, bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        )
        self.rb_combo.pack(side="left", padx=(4, 6))
        self.rb_alt = tk.Radiobutton(
            strat_row, text="严格交替", variable=self.strategy_var, value="alternate",
            command=self._on_config_changed, bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        )
        self.rb_alt.pack(side="left")

        self.alt_row = tk.Frame(b_st, bg="#FFFFFF")
        self.alt_row.pack(fill="x", pady=(0, 6))
        tk.Label(self.alt_row, text="交替首轮：", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).pack(side="left")
        self.rb_first_item = tk.Radiobutton(
            self.alt_row, text="道具优先", variable=self.first_kind_var, value="item",
            command=self._on_config_changed, bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        )
        self.rb_first_item.pack(side="left", padx=(4, 8))
        self.rb_first_money = tk.Radiobutton(
            self.alt_row, text="诗怀雅优先", variable=self.first_kind_var, value="money",
            command=self._on_config_changed, bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        )
        self.rb_first_money.pack(side="left")

        param_grid = tk.Frame(b_st, bg="#FFFFFF")
        param_grid.pack(fill="x", pady=(2, 4))
        tk.Label(param_grid, text="运行次数(0=无限):", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(param_grid, textvariable=self.cycles_var, width=8).grid(row=0, column=1, sticky="w", padx=(6, 14), pady=2)
        tk.Label(param_grid, text="刷新上限(0=不限):", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).grid(row=0, column=2, sticky="w", pady=2)
        ttk.Entry(param_grid, textvariable=self.max_refresh_var, width=8).grid(row=0, column=3, sticky="w", padx=(6, 0), pady=2)

        tk.Label(param_grid, text="新模板尺度:", bg="#FFFFFF", fg="#374151", font=("Microsoft YaHei UI", 9)).grid(row=1, column=0, sticky="w", pady=4)
        scale_box = tk.Frame(param_grid, bg="#FFFFFF")
        scale_box.grid(row=1, column=1, columnspan=3, sticky="w", padx=(4, 0), pady=4)
        tk.Radiobutton(
            scale_box, text="自动适配(推荐)", variable=self.scale_mode_var, value="auto",
            bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        ).pack(side="left", padx=(0, 8))
        tk.Radiobutton(
            scale_box, text="原生1.0", variable=self.scale_mode_var, value="native",
            bg="#FFFFFF", activebackground="#FFFFFF", font=("Microsoft YaHei UI", 9),
        ).pack(side="left")

        tk.Checkbutton(
            b_st, text="开始运行时自动最小化本窗口（防止遮挡模拟器）",
            variable=self.minimize_var, bg="#FFFFFF", activebackground="#FFFFFF",
            fg="#374151", font=("Microsoft YaHei UI", 9), anchor="w",
        ).pack(fill="x", pady=(4, 0))

        # ---- 右侧卡片 1：实时统计 ----
        c_stat, b_stat = self._create_card_pair(right_col, "实时统计")
        c_stat.pack(fill="x", pady=(0, 9))

        summary_bar = tk.Frame(b_stat, bg="#FFFFFF")
        summary_bar.pack(fill="x", pady=(0, 6))
        summary_bar.columnconfigure((0, 1), weight=1, uniform="stat_badge")
        self.total_bought_lbl = tk.Label(
            summary_bar, text="合计处理：0 次", bg="#EFF6FF", fg="#1D4ED8",
            font=("Microsoft YaHei UI", 9, "bold"), padx=10, pady=4, anchor="w",
        )
        self.total_bought_lbl.grid(row=0, column=0, sticky="ew", padx=(0, 4), pady=(0, 4))
        self.total_refresh_lbl = tk.Label(
            summary_bar, text="累计刷新：0 次", bg="#F3F4F6", fg="#374151",
            font=("Microsoft YaHei UI", 9, "bold"), padx=10, pady=4, anchor="w",
        )
        self.total_refresh_lbl.grid(row=0, column=1, sticky="ew", padx=(4, 0), pady=(0, 4))
        self.elapsed_lbl = tk.Label(
            summary_bar, text="已运行：00:00:00", bg="#ECFDF5", fg="#047857",
            font=("Microsoft YaHei UI", 9, "bold"), padx=10, pady=4, anchor="w",
        )
        self.elapsed_lbl.grid(row=1, column=0, sticky="ew", padx=(0, 4))
        self.avg_time_lbl = tk.Label(
            summary_bar, text="均耗时：--", bg="#FFFBEB", fg="#B45309",
            font=("Microsoft YaHei UI", 9, "bold"), padx=10, pady=4, anchor="w",
        )
        self.avg_time_lbl.grid(row=1, column=1, sticky="ew", padx=(4, 0))

        self.stat_detail_lbl = tk.Label(
            b_stat, text="暂未启动", bg="#FFFFFF", fg="#4B5563",
            font=("Microsoft YaHei UI", 9), anchor="w", justify="left", wraplength=470,
        )
        self.stat_detail_lbl.pack(fill="x")

        # ---- 右侧卡片 2：运行日志 ----
        c_log, b_log = self._create_card_pair(right_col, "运行日志")
        c_log.pack(fill="both", expand=True)

        log_top = tk.Frame(b_log, bg="#FFFFFF")
        log_top.pack(fill="x", pady=(0, 6))
        tk.Label(log_top, text="终端输出实时同步于此：", bg="#FFFFFF", fg="#6B7280", font=("Microsoft YaHei UI", 8)).pack(side="left")
        ttk.Button(log_top, text="打开目录", style="Tool.TButton", command=self._open_project_dir).pack(side="right", padx=(4, 0))
        ttk.Button(log_top, text="清空日志", style="Tool.TButton", command=self._clear_log).pack(side="right")

        log_wrap = tk.Frame(b_log, bg="#111827")
        log_wrap.pack(fill="both", expand=True)
        self.log_text = tk.Text(
            log_wrap, bg="#111827", fg="#E5E7EB", insertbackground="#FFFFFF",
            font=("Consolas", 9), wrap="word", relief="flat", padx=8, pady=8, state="disabled",
        )
        log_scroll = ttk.Scrollbar(log_wrap, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        log_scroll.pack(side="right", fill="y")

        # 日志着色标签
        self.log_text.tag_configure("err", foreground="#F87171")
        self.log_text.tag_configure("warn", foreground="#FBBF24")
        self.log_text.tag_configure("ok", foreground="#34D399")
        self.log_text.tag_configure("hit", foreground="#60A5FA")
        self.log_text.tag_configure("dim", foreground="#9CA3AF")

        # ---------- 底部操作栏 ----------
        footer = tk.Frame(self.root, bg="#FFFFFF", highlightbackground="#DCE2EA", highlightthickness=1, padx=14, pady=10)
        footer.pack(fill="x")

        self.start_btn = ttk.Button(footer, text="▶ 开始运行", style="Primary.TButton", command=self._on_start)
        self.start_btn.pack(side="left")
        self.stop_btn = ttk.Button(footer, text="■ 停止 (F12)", style="Danger.TButton", command=self._on_stop, state="disabled")
        self.stop_btn.pack(side="left", padx=(8, 14))

        self.live_diag_btn = ttk.Button(footer, text="诊断当前画面", style="Action.TButton", command=lambda: self._on_diagnose(True))
        self.live_diag_btn.pack(side="left", padx=(0, 6))
        self.offline_diag_btn = ttk.Button(footer, text="离线自检", style="Tool.TButton", command=lambda: self._on_diagnose(False))
        self.offline_diag_btn.pack(side="left", padx=(0, 6))
        ttk.Button(footer, text="保存配置", style="Tool.TButton", command=self._save_current_config_with_tip).pack(side="left")

        tk.Label(
            footer, text="提示：运行中按 F12 或甩鼠标到屏幕左上角急停（需管理员权限运行以控制管理员权限模拟器）",
            bg="#FFFFFF", fg="#6B7280", font=("Microsoft YaHei UI", 8),
        ).pack(side="right")

    def _refresh_operator_list(self) -> None:
        for w in self.op_row_widgets:
            w.destroy()
        self.op_row_widgets.clear()
        self.op_vars.clear()
        self._selected_op_idx = None

        for idx, op in enumerate(self.operators):
            var = tk.BooleanVar(value=bool(op.get("enabled", True)))
            self.op_vars.append(var)

            row = tk.Frame(self.op_inner, bg="#F9FAFB", padx=6, pady=3)
            row.pack(fill="x", expand=True)
            self.op_row_widgets.append(row)

            def _make_select(i: int, rf: tk.Frame):
                def _sel(_e=None):
                    self._selected_op_idx = i
                    for j, w in enumerate(self.op_row_widgets):
                        w.configure(bg="#DBEAFE" if j == i else "#F9FAFB")
                        for child in w.winfo_children():
                            if isinstance(child, (tk.Checkbutton, tk.Label)):
                                child.configure(bg="#DBEAFE" if j == i else "#F9FAFB")
                return _sel

            cb = tk.Checkbutton(
                row,
                text=f"{op['name']}  ({op['stem']})",
                variable=var,
                command=lambda i=idx: self._on_op_toggle(i),
                bg="#F9FAFB",
                activebackground="#F9FAFB",
                fg="#111827",
                font=("Microsoft YaHei UI", 9),
                anchor="w",
            )
            cb.pack(side="left", fill="x", expand=True)

            ok = _file_exists_any(self.base_dir, f"{op['stem']}.png") and _file_exists_any(self.base_dir, f"{op['stem']}1.png")
            tag = "内置" if op.get("builtin") else "自定义"
            status_txt = f"{tag} · {'就绪' if ok else '缺图'}"
            lbl = tk.Label(
                row, text=status_txt, bg="#F9FAFB",
                fg="#059669" if ok else "#DC2626", font=("Microsoft YaHei UI", 8),
            )
            lbl.pack(side="right", padx=(4, 2))
            row.bind("<Button-1>", _make_select(idx, row))
            lbl.bind("<Button-1>", _make_select(idx, row))
            lbl.bind("<MouseWheel>", lambda e: self.op_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))
            cb.bind("<MouseWheel>", lambda e: self.op_canvas.yview_scroll(int(-1 * (e.delta / 120)), "units"))

    def _on_op_toggle(self, idx: int) -> None:
        self.operators[idx]["enabled"] = bool(self.op_vars[idx].get())
        self._on_config_changed()

    def _set_all_ops(self, enabled: bool) -> None:
        for i, op in enumerate(self.operators):
            op["enabled"] = enabled
            if i < len(self.op_vars):
                self.op_vars[i].set(enabled)
        self._on_config_changed()

    def _add_operator(self) -> None:
        dlg = AddEntryDialog(
            self.root, self.base_dir, "添加买卖干员（叠层）", "干员名称：", True,
            "要求项目根目录或 local_images/ 中同时存在：\n  <前缀>.png（商店整卡）与 <前缀>1.png（备战席小人）",
        )
        self.root.wait_window(dlg)
        if dlg.result is None:
            return
        name, stem = dlg.result
        if any(o["stem"] == stem for o in self.operators):
            messagebox.showinfo("提示", f"前缀 {stem} 已在列表中。", parent=self.root)
            return
        self.operators.append({"name": name, "stem": stem, "enabled": True, "builtin": False})
        self._refresh_operator_list()
        self._on_config_changed()
        self._append_log(f"[配置] 已添加干员：{name} ({stem})")

    def _delete_selected_op(self) -> None:
        if self._selected_op_idx is None or self._selected_op_idx >= len(self.operators):
            messagebox.showinfo("提示", "请先点击某一行右侧文字选中要删除的自定义干员。", parent=self.root)
            return
        op = self.operators[self._selected_op_idx]
        if op.get("builtin"):
            messagebox.showinfo("提示", "内置干员不可删除，直接取消勾选即可禁用。", parent=self.root)
            return
        if not messagebox.askyesno("确认删除", f"确定从列表中移除自定义干员【{op['name']}】吗？（不会删除图片文件）", parent=self.root):
            return
        self.operators.pop(self._selected_op_idx)
        self._refresh_operator_list()
        self._on_config_changed()

    def _refresh_item_target_combos(self) -> None:
        item_labels = [_format_item_label(x["name"], x["stem"]) for x in self.items]
        self.item_combo["values"] = item_labels
        cur_item_stem = self.cfg.get("selected_item_stem", "")
        idx_i = next((i for i, x in enumerate(self.items) if x["stem"] == cur_item_stem), 0)
        if item_labels:
            self.selected_item_label_var.set(item_labels[idx_i])

        tgt_labels = [_format_item_label(x["name"], x["stem"]) for x in self.targets]
        self.target_combo["values"] = tgt_labels
        cur_tgt_stem = self.cfg.get("selected_target_stem", "")
        idx_t = next((i for i, x in enumerate(self.targets) if x["stem"] == cur_tgt_stem), 0)
        if tgt_labels:
            self.selected_target_label_var.set(tgt_labels[idx_t])

    def _add_item(self) -> None:
        dlg = AddEntryDialog(
            self.root, self.base_dir, "添加道具", "道具名称：", True,
            "要求项目根目录或 local_images/ 中同时存在：\n  <前缀>.png（商店卡牌）与 <前缀>1.png（装备栏小图标）",
        )
        self.root.wait_window(dlg)
        if dlg.result is None:
            return
        name, stem = dlg.result
        if any(x["stem"] == stem for x in self.items):
            messagebox.showinfo("提示", f"道具前缀 {stem} 已存在。", parent=self.root)
            return
        self.items.append({"name": name, "stem": stem, "builtin": False})
        self.cfg["selected_item_stem"] = stem
        self._refresh_item_target_combos()
        self._on_config_changed()
        self._append_log(f"[配置] 已添加道具：{name} ({stem})")

    def _add_target(self) -> None:
        dlg = AddEntryDialog(
            self.root, self.base_dir, "添加道具目标角色模型", "角色名称：", False,
            "要求项目根目录或 local_images/ 中存在：\n  <前缀>.png（战场角色模型截图）",
        )
        self.root.wait_window(dlg)
        if dlg.result is None:
            return
        name, stem = dlg.result
        if any(x["stem"] == stem for x in self.targets):
            messagebox.showinfo("提示", f"目标前缀 {stem} 已存在。", parent=self.root)
            return
        self.targets.append({"name": name, "stem": stem, "builtin": False})
        self.cfg["selected_target_stem"] = stem
        self._refresh_item_target_combos()
        self._on_config_changed()
        self._append_log(f"[配置] 已添加目标模型：{name} ({stem})")

    def _update_strategy_state(self) -> None:
        can_alt = self.enable_sh_var.get() and self.enable_item_var.get()
        self.rb_alt.configure(state="normal" if can_alt else "disabled")
        if not can_alt and self.strategy_var.get() == "alternate":
            self.strategy_var.set("combo")
        show_alt = can_alt and self.strategy_var.get() == "alternate"
        st = "normal" if show_alt else "disabled"
        self.rb_first_item.configure(state=st)
        self.rb_first_money.configure(state=st)

        it_st = "readonly" if self.enable_item_var.get() else "disabled"
        self.item_combo.configure(state=it_st)
        self.target_combo.configure(state=it_st)

    def _on_config_changed(self) -> None:
        self._update_strategy_state()
        self._reset_stats_preview()
        try:
            self._persist_config()
        except Exception:
            pass

    def _get_selected_item_dict(self) -> Optional[Dict[str, Any]]:
        lbl = self.selected_item_label_var.get()
        for x in self.items:
            if _format_item_label(x["name"], x["stem"]) == lbl:
                return x
        return self.items[0] if self.items else None

    def _get_selected_target_dict(self) -> Optional[Dict[str, Any]]:
        lbl = self.selected_target_label_var.get()
        for x in self.targets:
            if _format_item_label(x["name"], x["stem"]) == lbl:
                return x
        return self.targets[0] if self.targets else None

    def _build_run_config(self) -> core.RunConfig:
        drop_x = float(self.drop_x_var.get().strip())
        drop_y = float(self.drop_y_var.get().strip())
        if not (0.0 <= drop_x <= 1.0 and 0.0 <= drop_y <= 1.0):
            raise ValueError("落点比例 X / Y 必须在 0.0 ~ 1.0 之间！")

        cycles = int(self.cycles_var.get().strip())
        max_refresh = int(self.max_refresh_var.get().strip())
        if cycles < 0 or max_refresh < 0:
            raise ValueError("运行次数和刷新上限不能为负数！")

        sel_item_d = self._get_selected_item_dict()
        sel_tgt_d = self._get_selected_target_dict()
        ops = [
            core.OperatorDef(
                name=str(o["name"]),
                stem=str(o["stem"]),
                enabled=bool(self.op_vars[i].get()) if i < len(self.op_vars) else bool(o.get("enabled", True)),
                builtin=bool(o.get("builtin", False)),
            )
            for i, o in enumerate(self.operators)
        ]

        return core.RunConfig(
            enable_shihuaiya=bool(self.enable_sh_var.get()),
            operators=ops,
            enable_item=bool(self.enable_item_var.get()),
            selected_item=core.ItemDef(sel_item_d["name"], sel_item_d["stem"], bool(sel_item_d.get("builtin", False))) if sel_item_d else None,
            selected_target=core.TargetCharDef(sel_tgt_d["name"], sel_tgt_d["stem"], bool(sel_tgt_d.get("builtin", False))) if sel_tgt_d else None,
            strategy_mode=self.strategy_var.get(),
            first_kind=self.first_kind_var.get(),
            drop_ratio_x=drop_x,
            drop_ratio_y=drop_y,
            cycles=cycles,
            max_refresh=max_refresh,
            new_tpl_scale_mode=self.scale_mode_var.get(),
        )

    def _persist_config(self) -> None:
        sel_item_d = self._get_selected_item_dict()
        sel_tgt_d = self._get_selected_target_dict()
        for i, op in enumerate(self.operators):
            if i < len(self.op_vars):
                op["enabled"] = bool(self.op_vars[i].get())

        data = {
            "enable_shihuaiya": bool(self.enable_sh_var.get()),
            "operators": self.operators,
            "enable_item": bool(self.enable_item_var.get()),
            "items": self.items,
            "selected_item_stem": sel_item_d["stem"] if sel_item_d else "",
            "targets": self.targets,
            "selected_target_stem": sel_tgt_d["stem"] if sel_tgt_d else "",
            "strategy_mode": self.strategy_var.get(),
            "first_kind": self.first_kind_var.get(),
            "drop_ratio_x": self._safe_float(self.drop_x_var.get(), 0.50),
            "drop_ratio_y": self._safe_float(self.drop_y_var.get(), 0.68),
            "cycles": self._safe_int(self.cycles_var.get(), 0),
            "max_refresh": self._safe_int(self.max_refresh_var.get(), 200),
            "new_tpl_scale_mode": self.scale_mode_var.get(),
            "minimize_on_run": bool(self.minimize_var.get()),
        }
        save_gui_config(self.base_dir, data)
        self.cfg = data

    @staticmethod
    def _safe_float(val: str, default: float) -> float:
        try:
            return float(val.strip())
        except Exception:
            return default

    @staticmethod
    def _safe_int(val: str, default: int) -> int:
        try:
            return int(val.strip())
        except Exception:
            return default

    def _save_current_config_with_tip(self) -> None:
        try:
            self._build_run_config()  # 顺便校验数值合法性
            self._persist_config()
            self._append_log(f"[配置] 已保存当前配置到 {CONFIG_FILENAME}")
        except Exception as exc:
            messagebox.showwarning("参数有误", str(exc), parent=self.root)

    def _reset_stats_preview(self) -> None:
        if self.is_running:
            return
        names: List[str] = []
        if self.enable_sh_var.get():
            names.append("诗怀雅(赚钱)")
        for i, op in enumerate(self.operators):
            en = bool(self.op_vars[i].get()) if i < len(self.op_vars) else bool(op.get("enabled", True))
            if en:
                names.append(f"{op['name']}(叠层)")
        if self.enable_item_var.get():
            d = self._get_selected_item_dict()
            t = self._get_selected_target_dict()
            if d and t:
                names.append(f"{d['name']}→{t['name']}")
        if names:
            self.stat_detail_lbl.configure(text="当前启用：" + "  |  ".join(names))
        else:
            self.stat_detail_lbl.configure(text="请至少勾选一项功能后再开始运行")

    def _set_running_ui(self, running: bool, status_text: str, badge_bg: str) -> None:
        self.is_running = running
        self.start_btn.configure(state="disabled" if running else "normal")
        self.live_diag_btn.configure(state="disabled" if running else "normal")
        self.offline_diag_btn.configure(state="disabled" if running else "normal")
        self.stop_btn.configure(state="normal" if running else "disabled")
        self.status_badge.configure(text=status_text, bg=badge_bg)

    def _on_start(self) -> None:
        if self.is_running:
            return
        try:
            run_cfg = self._build_run_config()
            if not run_cfg.enable_shihuaiya and not run_cfg.active_operators() and not run_cfg.enable_item:
                raise ValueError("请至少勾选一项功能（诗怀雅赚钱 / 买卖干员 / 购买道具并使用）！")
            self._persist_config()
        except Exception as exc:
            messagebox.showwarning("无法启动", str(exc), parent=self.root)
            return

        self._set_running_ui(True, "● 运行中", "#059669")
        self._is_automating = True
        self._run_start_mono = None
        self._last_elapsed_sec = 0.0
        self._last_counts = {}
        self._last_bought = 0
        self._last_refreshes = 0
        self._last_avg_map = {}
        self.total_bought_lbl.configure(text="合计处理：0 次")
        self.total_refresh_lbl.configure(text="累计刷新：0 次")
        self.elapsed_lbl.configure(text="已运行：00:00:00")
        self.avg_time_lbl.configure(text="均耗时：--")
        self._append_log(f"\n[{time.strftime('%H:%M:%S')}] 启动任务...")

        self._did_minimize = bool(self.minimize_var.get())
        if self._did_minimize:
            self.root.iconify()

        self.stop_ctrl = core.StopController(
            on_hotkey=lambda: self.msg_queue.put(("log", "\n[热键] 检测到按下 F12，正在安全停止..."))
        )
        self.stop_ctrl.start()

        def _worker() -> None:
            result_state = "error"
            try:
                result_state = core.run_unified_automation(
                    self.base_dir,
                    run_cfg,
                    self.stop_ctrl,  # type: ignore[arg-type]
                    lambda msg: self.msg_queue.put(("log", msg)),
                    lambda counts, bought, refreshes: self.msg_queue.put(("stats", (counts, bought, refreshes))),
                    time_stats_fn=lambda elapsed, avg_map: self.msg_queue.put(("time_stats", (elapsed, avg_map))),
                )
            except Exception as exc:
                self.msg_queue.put(("log", f"\n[错误] 启动失败：{exc}"))
                result_state = "error"
            finally:
                if self.stop_ctrl is not None:
                    self.stop_ctrl.stop()
                self.msg_queue.put(("done", result_state))

        self.worker = threading.Thread(target=_worker, daemon=True)
        self.worker.start()

    def _on_stop(self) -> None:
        if self.stop_ctrl is not None:
            self.stop_ctrl.request_stop()
            self._append_log("[指令] 已发送停止请求，等待当前动作安全结束...")

    def _on_diagnose(self, live: bool) -> None:
        if self.is_running:
            return
        try:
            run_cfg = self._build_run_config()
            self._persist_config()
        except Exception as exc:
            messagebox.showwarning("参数有误", str(exc), parent=self.root)
            return

        self._set_running_ui(True, "● 诊断中", "#0F766E")
        self._append_log(f"\n[{time.strftime('%H:%M:%S')}] 开始{'实机画面' if live else '离线参考图'}诊断...")

        def _diag_worker() -> None:
            try:
                core.run_diagnostic(
                    self.base_dir,
                    run_cfg,
                    live=live,
                    log_fn=lambda msg: self.msg_queue.put(("log", msg)),
                )
                self.msg_queue.put(("done", "diag_ok"))
            except Exception as exc:
                self.msg_queue.put(("log", f"\n[错误] 诊断失败：{exc}"))
                self.msg_queue.put(("done", "error"))

        self.worker = threading.Thread(target=_diag_worker, daemon=True)
        self.worker.start()

    def _append_log(self, msg: str) -> None:
        tag = ""
        if "[错误]" in msg:
            tag = "err"
        elif "[警告]" in msg or "[提示]" in msg:
            tag = "warn"
        elif "[完成]" in msg or "[计时]" in msg:
            tag = "ok"
        elif "[发现]" in msg or "[二次定位]" in msg:
            tag = "hit"
        elif "[刷新]" in msg:
            tag = "dim"

        self.log_text.configure(state="normal")
        self.log_text.insert("end", msg + "\n", tag)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_project_dir(self) -> None:
        try:
            os.startfile(self.base_dir)
        except Exception as exc:
            messagebox.showerror("错误", f"无法打开目录：{exc}", parent=self.root)

    def _render_stats_detail(self) -> None:
        if not self._last_counts:
            return
        parts: List[str] = []
        for k, v in self._last_counts.items():
            if k in self._last_avg_map:
                parts.append(f"{k}：{v} 次 (均 {self._last_avg_map[k]:.1f}s)")
            else:
                parts.append(f"{k}：{v} 次")
        self.stat_detail_lbl.configure(text="  |  ".join(parts))

    def _update_time_badges(self, elapsed_sec: float) -> None:
        self.elapsed_lbl.configure(text=f"已运行：{core.format_duration(elapsed_sec)}")
        if self._last_bought > 0 and elapsed_sec > 0:
            self.avg_time_lbl.configure(text=f"均耗时：{elapsed_sec / self._last_bought:.1f}s/次")
        else:
            self.avg_time_lbl.configure(text="均耗时：--")

    def _poll_queue(self) -> None:
        while True:
            try:
                kind, payload = self.msg_queue.get_nowait()
            except queue.Empty:
                break

            if kind == "log":
                self._append_log(str(payload))
            elif kind == "stats":
                counts, bought, refreshes = payload
                self._last_counts = dict(counts)
                self._last_bought = bought
                self._last_refreshes = refreshes
                self.total_bought_lbl.configure(text=f"合计处理：{bought} 次")
                self.total_refresh_lbl.configure(text=f"累计刷新：{refreshes} 次")
                self._render_stats_detail()
            elif kind == "time_stats":
                elapsed, avg_map = payload
                self._last_elapsed_sec = float(elapsed)
                self._last_avg_map = dict(avg_map)
                if self._is_automating and elapsed > 0 and self._run_start_mono is None:
                    self._run_start_mono = time.monotonic() - self._last_elapsed_sec
                self._update_time_badges(self._last_elapsed_sec)
                self._render_stats_detail()
            elif kind == "done":
                state = str(payload)
                self._is_automating = False
                self._run_start_mono = None
                if state != "diag_ok":
                    self._update_time_badges(self._last_elapsed_sec)
                if state == "completed":
                    self._set_running_ui(False, "● 已完成", "#2563EB")
                elif state == "stopped":
                    self._set_running_ui(False, "● 已停止", "#64748B")
                elif state == "diag_ok":
                    self._set_running_ui(False, "● 待机中", "#334155")
                else:
                    self._set_running_ui(False, "● 异常暂停", "#DC2626")

                if self._did_minimize:
                    self._did_minimize = False
                    try:
                        self.root.deiconify()
                        self.root.lift()
                    except Exception:
                        pass

        # 运行期间每秒实时刷新计时器显示
        if self._is_automating and self._run_start_mono is not None:
            self._update_time_badges(time.monotonic() - self._run_start_mono)

        self.root.after(100, self._poll_queue)

    def _on_close(self) -> None:
        try:
            self._persist_config()
        except Exception:
            pass
        if self.stop_ctrl is not None:
            self.stop_ctrl.request_stop()
            self.stop_ctrl.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    core.enable_dpi_awareness()
    base_dir = os.path.dirname(os.path.abspath(__file__))
    app = AutomationGUI(base_dir)
    app.run()


if __name__ == "__main__":
    main()
