"""
明日方舟·卫戍协议 统一自动化引擎（供 app_gui.py 可视化界面调用）

支持通过 RunConfig 自由组合：
  1) 诗怀雅赚钱：双击买入 -> 拖光装备栏发光/普通金币 -> 单击出售
  2) 任意勾选的叠层干员买卖：双击买入 -> 备战席定位 -> 单击出售
  3) 任意道具购买并使用：双击买入 -> 装备栏定位小图标 -> 拖到指定目标角色模型
  4) 配合策略：
     - combo（同屏全买）：商店出现任一已启用目标就买完再刷新（可优先诗怀雅）
     - alternate（严格交替）：在“诗怀雅赚钱”与“道具使用”之间一个隔一个交替购买
"""

import ctypes
import ctypes.wintypes
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

import cv2
import numpy as np
import pyautogui
import win32con
import win32gui
from pynput import keyboard


# ==================== 常量与默认基准配置 ====================
REF_WINDOW_SIZE = (833, 491)       # 基准参考截图尺寸（诗怀雅/刷新/金币/出售等旧模板）
REF_NEW_TPL_FACTOR = 2.0           # 新模板（三干员/身份牌/卡涅利安）相对基准窗口的参考倍率

# 模板匹配阈值
THRESH_SH_CARD = 0.66
THRESH_SH_CARD_HIGH = 0.78
THRESH_SH_FACE = 0.63
THRESH_SH_NAME = 0.62

THRESH_STK_CARD = 0.60
THRESH_STK_CARD_HIGH = 0.90
THRESH_STK_NAME = 0.72

THRESH_ITEM_CARD = 0.60
THRESH_ITEM_CARD_HIGH = 0.90
THRESH_ITEM_NAME = 0.72
THRESH_ITEM_ICON = 0.62
THRESH_TARGET_MODEL = 0.58

THRESH_BENCH_SH = 0.56
THRESH_BENCH_STK = 0.60
THRESH_BENCH_DRAG = 0.58
THRESH_COIN = 0.65
THRESH_REFRESH = 0.70
THRESH_SELL = 0.72

# 子区域裁剪比例 (x0, y0, x1, y1)
SH_FACE_RATIO = (0.47, 0.12, 0.97, 0.61)
SH_NAME_RATIO = (0.20, 0.82, 0.74, 0.97)
STK_NAME_RATIO = (0.20, 0.82, 0.80, 0.97)
DRAG_CORE_RATIO = (0.18, 0.10, 0.92, 0.78)

# 归一化搜索区域 ROI (x_min, y_min, x_max, y_max)
ROI_SHOP_SH = (0.04, 0.66, 0.94, 1.00)
ROI_SHOP_NEW = (0.03, 0.58, 0.96, 1.00)
ROI_REFRESH = (0.74, 0.52, 1.00, 0.82)
ROI_EQUIP = (0.30, 0.49, 0.79, 0.67)
ROI_BOARD = (0.00, 0.00, 1.00, 0.56)      # 拖拽中略微放宽上界，兼容轻微位移
ROI_BOARD_DRAG = (0.00, 0.00, 1.00, 0.65)
ROI_BENCH_SH = (0.06, 0.54, 0.84, 0.77)
ROI_BENCH_STK = (0.04, 0.48, 0.90, 0.82)
ROI_BENCH_DRAG = (0.03, 0.50, 0.90, 0.84)
ROI_FULL = (0.00, 0.00, 1.00, 1.00)

# 多倍率候选
SCALES_CARD = (1.0, 0.94, 1.06, 0.88, 1.12)
SCALES_UI_FACTORS = (1.0, 0.94, 1.06, 0.85, 1.15)

# 动作延迟（秒）
DELAY_BEFORE_START = 3.0
DELAY_AFTER_REFRESH = 0.40
DELAY_DOUBLE_CLICK = 0.09
DELAY_AFTER_BUY_CHECK = 0.45
DELAY_COIN_SYNTHESIS = 0.60
DELAY_AFTER_BUY_STK = 0.60
DELAY_DRAG_SETTLE = 0.30
DELAY_AFTER_DRAG = 0.45
DELAY_AFTER_CLICK_CHAR = 0.35
DELAY_AFTER_SELL = 0.45
DELAY_ITEM_SETTLE = 0.50
DELAY_ITEM_DRAG_SETTLE = 0.28

BENCH_POLL_TIMES = 15
ITEM_ICON_POLL_TIMES = 12
TARGET_MODEL_POLL_TIMES = 6
MAX_COIN_DRAG = 10
MAX_ITEM_BUY_FAIL_STREAK = 3
STOP_HOTKEY = keyboard.Key.f12
# ============================================================


@dataclass
class OperatorDef:
    """叠层买卖干员配置（整卡 <stem>.png + 备战席小人 <stem>1.png）"""
    name: str
    stem: str
    enabled: bool = True
    builtin: bool = False


@dataclass
class ItemDef:
    """道具配置（整卡 <stem>.png + 装备栏小图标 <stem>1.png）"""
    name: str
    stem: str
    builtin: bool = False


@dataclass
class TargetCharDef:
    """道具拖拽目标角色配置（模型图 <stem>.png）"""
    name: str
    stem: str
    builtin: bool = False


@dataclass
class RunConfig:
    """一次自动化任务的完整运行配置"""
    enable_shihuaiya: bool = True
    operators: List[OperatorDef] = field(default_factory=list)
    enable_item: bool = False
    selected_item: Optional[ItemDef] = None
    selected_target: Optional[TargetCharDef] = None
    # 配合模式："combo"=同屏全买（优先诗怀雅） / "alternate"=诗怀雅与道具严格交替
    strategy_mode: str = "combo"
    # 严格交替首轮："item"=道具优先 / "money"=诗怀雅优先
    first_kind: str = "item"
    # 拖拽到目标模型上的落点比例 (rx, ry)
    drop_ratio_x: float = 0.50
    drop_ratio_y: float = 0.68
    # 运行轮数/目标次数（0 = 持续循环直到 F12）
    cycles: int = 0
    # 单次寻卡最大连续刷新次数（0 = 不限制）
    max_refresh: int = 200
    # 模板尺度模式："auto"=自动兼容 2.0x 与 1.0x 等不同窗口 / "native"=实机原生倍率 1.0
    new_tpl_scale_mode: str = "auto"

    def active_operators(self) -> List[OperatorDef]:
        return [op for op in self.operators if op.enabled]


@dataclass
class MatchResult:
    """模板匹配结果"""
    found: bool
    score: float
    center_x: int
    center_y: int
    box: Tuple[int, int, int, int]
    scale: float = 1.0


class StopRequested(Exception):
    """用户按下急停热键或点击停止按钮"""


class StopController:
    """统一管理 UI 停止按钮与全局 F12 热键中断"""

    def __init__(self, stop_key: keyboard.Key = STOP_HOTKEY, on_hotkey: Optional[Callable[[], None]] = None) -> None:
        self.stop_key = stop_key
        self._on_hotkey = on_hotkey
        self._stop_event = threading.Event()
        self._listener: Optional[keyboard.Listener] = None

    def start(self) -> None:
        self._stop_event.clear()

        def _on_press(key) -> None:
            if key == self.stop_key and not self._stop_event.is_set():
                self._stop_event.set()
                if self._on_hotkey is not None:
                    self._on_hotkey()

        self._listener = keyboard.Listener(on_press=_on_press)
        self._listener.daemon = True
        self._listener.start()

    def request_stop(self) -> None:
        self._stop_event.set()

    def stop(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def check(self) -> None:
        if self._stop_event.is_set():
            raise StopRequested("收到停止指令")

    def sleep(self, seconds: float) -> None:
        end_time = time.perf_counter() + seconds
        while True:
            self.check()
            remaining = end_time - time.perf_counter()
            if remaining <= 0:
                break
            time.sleep(min(0.05, remaining))


def enable_dpi_awareness() -> None:
    """开启 Windows 高 DPI 物理像素感知，防止截图尺寸与鼠标坐标错位"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def imread_unicode(path: str) -> np.ndarray:
    """兼容中文路径的 OpenCV 图像读取"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"缺少必需的模板图片: {path}")
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法解码图像文件（格式可能损坏）: {path}")
    return img


def detect_name_ratio(
    card: np.ndarray,
    fallback: Tuple[float, float, float, float],
) -> Tuple[float, float, float, float]:
    """自动检测卡牌底部白字名称的紧凑包围盒，失败时回退 fallback"""
    h, w = card.shape[:2]
    y0, y1 = int(h * 0.82), int(h * 0.97)
    x0, x1 = int(w * 0.20), int(w * 0.80)
    sub = card[y0:y1, x0:x1]
    if sub.size == 0:
        return fallback
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    mask = (gray > 185).astype(np.uint8)
    xs = np.where(mask.sum(axis=0) > 1)[0]
    ys = np.where(mask.sum(axis=1) > 1)[0]
    if len(xs) == 0 or len(ys) == 0:
        return fallback
    return (
        max(0, x0 + int(xs[0]) - 2) / w,
        max(0, y0 + int(ys[0]) - 2) / h,
        min(w, x0 + int(xs[-1]) + 3) / w,
        min(h, y0 + int(ys[-1]) + 3) / h,
    )


def get_window_visible_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """获取去除隐形阴影边框后的实际可见窗口矩形 (left, top, width, height)"""
    try:
        rect = ctypes.wintypes.RECT()
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, 9, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if res == 0:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return l, t, r - l, b - t


def locate_region_by_refresh_vision(matcher: "UnifiedMatcher", log_fn: Callable[[str], None]) -> Optional[Tuple[int, int, int, int]]:
    """兜底方案：在全屏截图中定位刷新按钮（支持常见倍率），反推游戏区域坐标"""
    pil_full = pyautogui.screenshot()
    full_bgr = cv2.cvtColor(np.array(pil_full), cv2.COLOR_RGB2BGR)
    fh, fw = full_bgr.shape[:2]

    best_hit: Optional[Tuple[float, float, int, int, int, int]] = None
    for s in (1.0, 2.0, 1.5, 1.25, 0.8, 1.75):
        for tpl_key, ref_x, ref_y in (("refresh", 728, 300), ("refresh_bottom", 728, 315)):
            tpl = matcher.get_tpl(tpl_key, s)
            th, tw = tpl.shape[:2]
            if fh < th or fw < tw:
                continue
            res = cv2.matchTemplate(full_bgr, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val >= 0.78 and (best_hit is None or max_val > best_hit[0]):
                best_hit = (max_val, s, int(max_loc[0]), int(max_loc[1]), ref_x, ref_y)

    if best_hit is not None:
        max_val, s, mx, my, rx, ry = best_hit
        win_x = max(0, int(round(mx - rx * s)))
        win_y = max(0, int(round(my - ry * s)))
        win_w = min(int(round(REF_WINDOW_SIZE[0] * s)), fw - win_x)
        win_h = min(int(round(REF_WINDOW_SIZE[1] * s)), fh - win_y)
        matcher.active_scale = s
        log_fn(
            f"[窗口] 通过屏幕视觉定位到游戏区域（置信度={max_val:.3f}, 估算倍率={s:.2f}）: "
            f"位置=({win_x}, {win_y}) 尺寸={win_w}x{win_h}"
        )
        return win_x, win_y, win_w, win_h
    return None


def find_emulator_window(matcher: "UnifiedMatcher", log_fn: Callable[[str], None]) -> Tuple[int, Tuple[int, int, int, int]]:
    """查找 MuMu 模拟器 / 明日方舟窗口，失败时尝试视觉反推"""
    candidates: List[Tuple[int, str, Tuple[int, int, int, int]]] = []

    def _enum_cb(hwnd: int, _) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd) or ""
        if any(kw in title for kw in ("MuMu", "明日方舟")):
            rect = get_window_visible_rect(hwnd)
            if rect[2] >= 300 and rect[3] >= 200:
                candidates.append((hwnd, title, rect))

    try:
        win32gui.EnumWindows(_enum_cb, None)
    except Exception as exc:
        log_fn(f"[提示] 枚举系统窗口受限（{exc}），尝试通过屏幕图像直接定位...")

    if not candidates:
        vision_rect = locate_region_by_refresh_vision(matcher, log_fn)
        if vision_rect is not None:
            return 0, vision_rect
        raise RuntimeError(
            "未找到可见的 MuMu 模拟器或《明日方舟》窗口！\n"
            "请确认：1) 模拟器已打开且未最小化、画面停留在商店页面；"
            "2) 若模拟器和脚本权限不同，请以管理员身份运行。"
        )

    candidates.sort(key=lambda item: ("MuMu" in item[1], item[2][2] * item[2][3]), reverse=True)
    hwnd, title, rect = candidates[0]

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)
        rect = get_window_visible_rect(hwnd)

    log_fn(f"[窗口] 已锁定目标窗口: '{title}' | 位置=({rect[0]}, {rect[1]}) 尺寸={rect[2]}x{rect[3]}")
    matcher.calibrate_scale(rect[2], rect[3])
    return hwnd, rect


def activate_window(hwnd: int) -> None:
    if hwnd == 0:
        return
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


class UnifiedMatcher:
    """统一图像识别引擎：支持按模块独立处理自定义图片与跨窗口尺度缩放"""

    def __init__(self, base_dir: str, config: RunConfig, log_fn: Callable[[str], None]) -> None:
        self.base_dir = base_dir
        self.config = config
        self.log = log_fn
        self.active_scale = 1.0
        self._last_drag_scale: Optional[float] = None
        self._cache: Dict[Tuple[str, float], np.ndarray] = {}
        self._base: Dict[str, np.ndarray] = {}
        self._is_custom: Dict[str, bool] = {}  # 按单个模板记录是否来自 local_images/
        self.last_shop_debug = ""
        self.last_drag_debug = ""

        # ---------- 公共 UI 模板 ----------
        tpl_refresh = self._load_tpl("refresh", "shuaxin.png")
        rh = tpl_refresh.shape[0]
        self._base["refresh_bottom"] = tpl_refresh[min(14, rh // 2):, :]
        self._is_custom["refresh_bottom"] = self._is_custom["refresh"]
        self._load_tpl("sell", "chushou.png")

        # ---------- 诗怀雅赚钱模板（启用时加载，诊断模式始终加载） ----------
        if config.enable_shihuaiya:
            tpl_sh_card = self._load_tpl("sh_card", "shihuaiya.png")
            tpl_sh_char = self._load_tpl("sh_char", "shihuaiya1.png")
            custom_drag = os.path.join(self.base_dir, "local_images", "shihuaiya_drag.png")
            custom_char = os.path.join(self.base_dir, "local_images", "shihuaiya1.png")
            if os.path.exists(custom_drag):
                tpl_drag = self._load_tpl("sh_drag", "shihuaiya_drag.png")
            elif os.path.exists(custom_char):
                self._base["sh_drag"] = tpl_sh_char
                self._is_custom["sh_drag"] = True
                tpl_drag = tpl_sh_char
            else:
                tpl_drag = self._load_tpl("sh_drag", "shihuaiya_drag.png", fallback="shihuaiya1.png")

            self._load_tpl("coin_glow", "faguangjinbi.png")
            self._load_tpl("coin_normal", "putongjinbi.png")

            ch, cw = tpl_sh_card.shape[:2]
            fx0, fy0, fx1, fy1 = SH_FACE_RATIO
            self._base["sh_face"] = tpl_sh_card[
                int(ch * fy0):max(int(ch * fy0) + 4, int(ch * fy1)),
                int(cw * fx0):max(int(cw * fx0) + 4, int(cw * fx1)),
            ]
            self._is_custom["sh_face"] = self._is_custom["sh_card"]

            nx0, ny0, nx1, ny1 = detect_name_ratio(tpl_sh_card, SH_NAME_RATIO)
            self._base["sh_name"] = tpl_sh_card[
                int(ch * ny0):max(int(ch * ny0) + 4, int(ch * ny1)),
                int(cw * nx0):max(int(cw * nx0) + 4, int(cw * nx1)),
            ]
            self._is_custom["sh_name"] = self._is_custom["sh_card"]

            bh, bw = tpl_sh_char.shape[:2]
            self._base["sh_char_core"] = tpl_sh_char[4:max(5, bh - 8), 6:max(7, bw - 6)]
            self._is_custom["sh_char_core"] = self._is_custom["sh_char"]

            dh, dw = tpl_drag.shape[:2]
            dx0, dy0, dx1, dy1 = DRAG_CORE_RATIO
            self._base["sh_drag_core"] = tpl_drag[
                int(dh * dy0):max(int(dh * dy0) + 8, int(dh * dy1)),
                int(dw * dx0):max(int(dw * dx0) + 8, int(dw * dx1)),
            ]
            self._is_custom["sh_drag_core"] = self._is_custom["sh_drag"]

        # ---------- 已勾选叠层干员模板 ----------
        for op in config.active_operators():
            card = self._load_tpl(f"stk_card:{op.stem}", f"{op.stem}.png")
            self._load_tpl(f"stk_bench:{op.stem}", f"{op.stem}1.png")
            sch, scw = card.shape[:2]
            nx0, ny0, nx1, ny1 = detect_name_ratio(card, STK_NAME_RATIO)
            self._base[f"stk_name:{op.stem}"] = card[
                int(sch * ny0):max(int(sch * ny0) + 4, int(sch * ny1)),
                int(scw * nx0):max(int(scw * nx0) + 4, int(scw * nx1)),
            ]
            self._is_custom[f"stk_name:{op.stem}"] = self._is_custom[f"stk_card:{op.stem}"]

        # ---------- 道具与目标角色模型模板 ----------
        if config.enable_item:
            if config.selected_item is None or config.selected_target is None:
                raise ValueError("已勾选“购买道具并使用”，请先选择道具和使用目标角色！")
            item_stem = config.selected_item.stem
            target_stem = config.selected_target.stem
            card = self._load_tpl("item_card", f"{item_stem}.png")
            ich, icw = card.shape[:2]
            nx0, ny0, nx1, ny1 = detect_name_ratio(card, STK_NAME_RATIO)
            self._base["item_name"] = card[
                int(ich * ny0):max(int(ich * ny0) + 4, int(ich * ny1)),
                int(icw * nx0):max(int(icw * nx0) + 4, int(icw * nx1)),
            ]
            self._is_custom["item_name"] = self._is_custom["item_card"]
            self._load_tpl("item_icon", f"{item_stem}1.png")
            self._load_tpl("target_model", f"{target_stem}.png")

    def _load_tpl(self, key: str, filename: str, fallback: Optional[str] = None) -> np.ndarray:
        """优先加载 local_images/ 中的同名图片，且按单个模板独立记录来源"""
        custom_path = os.path.join(self.base_dir, "local_images", filename)
        if os.path.exists(custom_path):
            img = imread_unicode(custom_path)
            self._base[key] = img
            self._is_custom[key] = True
            self.log(f"[模板] 使用本地自定义截图: local_images/{filename}")
            return img

        default_path = os.path.join(self.base_dir, filename)
        if os.path.exists(default_path):
            img = imread_unicode(default_path)
            self._base[key] = img
            self._is_custom[key] = False
            return img

        if fallback is not None:
            return self._load_tpl(key, fallback)
        raise FileNotFoundError(f"缺少必需的模板图片: {default_path}")

    def calibrate_scale(self, win_width: int, win_height: int) -> None:
        """根据窗口实际尺寸计算相对基准 833x491 的缩放倍率"""
        if abs(win_width - REF_WINDOW_SIZE[0]) <= 12 and abs(win_height - REF_WINDOW_SIZE[1]) <= 12:
            self.active_scale = 1.0
            return
        scale_h = max(0.4, (win_height - 32) / float(REF_WINDOW_SIZE[1] - 32))
        scale_w = max(0.4, win_width / float(REF_WINDOW_SIZE[0]))
        if abs(scale_h - scale_w) <= 0.08:
            self.active_scale = (scale_h + scale_w) / 2.0
        else:
            self.active_scale = scale_h
        self.log(
            f"[缩放] 窗口尺寸 {win_width}x{win_height}（基准 {REF_WINDOW_SIZE[0]}x{REF_WINDOW_SIZE[1]}），"
            f"active_scale={self.active_scale:.3f}"
        )

    def _scales_for_key(self, key: str, is_new_tpl: bool, factors: Tuple[float, ...]) -> Tuple[float, ...]:
        """计算某模板在当前窗口下应尝试的倍率列表（兼容 custom / 2.0x 新模板 / 1.0x 旧模板）"""
        if self._is_custom.get(key, False):
            return tuple(round(f, 3) for f in factors)

        if is_new_tpl:
            if self.config.new_tpl_scale_mode == "native":
                return tuple(round(f, 3) for f in factors)
            # 自动模式：若接近家里 ~2.0x 窗口，则直接使用原生 1.0 倍率；否则按 active_scale/2.0 等比适配
            if abs(self.active_scale - REF_NEW_TPL_FACTOR) <= 0.28:
                base = 1.0
            else:
                base = self.active_scale / REF_NEW_TPL_FACTOR
            return tuple(round(base * f, 3) for f in factors)

        return tuple(round(self.active_scale * f, 3) for f in factors)

    def get_tpl(self, key: str, scale: float = 1.0) -> np.ndarray:
        s = round(scale, 3)
        if abs(s - 1.0) < 0.015:
            return self._base[key]
        ck = (key, s)
        if ck not in self._cache:
            base = self._base[key]
            nw = max(4, int(round(base.shape[1] * s)))
            nh = max(4, int(round(base.shape[0] * s)))
            interp = cv2.INTER_AREA if s < 1.0 else cv2.INTER_CUBIC
            self._cache[ck] = cv2.resize(base, (nw, nh), interpolation=interp)
        return self._cache[ck]

    @staticmethod
    def _crop_roi(frame: np.ndarray, roi: Tuple[float, float, float, float]):
        fh, fw = frame.shape[:2]
        x1 = max(0, int(fw * roi[0]))
        y1 = max(0, int(fh * roi[1]))
        x2 = min(fw, int(fw * roi[2]))
        y2 = min(fh, int(fh * roi[3]))
        return frame[y1:y2, x1:x2], x1, y1

    def _match_best(
        self,
        frame: np.ndarray,
        template: np.ndarray,
        roi: Tuple[float, float, float, float],
        threshold: float,
        scale: float = 1.0,
    ) -> MatchResult:
        roi_img, ox, oy = self._crop_roi(frame, roi)
        th, tw = template.shape[:2]
        if roi_img.shape[0] < th or roi_img.shape[1] < tw:
            return MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0), scale)
        res = cv2.matchTemplate(roi_img, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        x = ox + int(max_loc[0])
        y = oy + int(max_loc[1])
        return MatchResult(bool(max_val >= threshold), float(max_val), x + tw // 2, y + th // 2, (x, y, tw, th), scale)

    def _verify_card(
        self, frame: np.ndarray, res: MatchResult, name_key: str, face_key: Optional[str]
    ) -> Tuple[float, float]:
        x, y, w, h = res.box
        s = res.scale
        pad = max(6, int(8 * s))
        fh, fw = frame.shape[:2]
        patch = frame[max(0, y - pad):min(fh, y + h + pad), max(0, x - pad):min(fw, x + w + pad)]

        name_score = 0.0
        face_score = 0.0
        tpl_name = self.get_tpl(name_key, s)
        if patch.shape[0] >= tpl_name.shape[0] and patch.shape[1] >= tpl_name.shape[1]:
            _, name_score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(patch, tpl_name, cv2.TM_CCOEFF_NORMED))
        if face_key is not None:
            tpl_face = self.get_tpl(face_key, s)
            if patch.shape[0] >= tpl_face.shape[0] and patch.shape[1] >= tpl_face.shape[1]:
                _, face_score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(patch, tpl_face, cv2.TM_CCOEFF_NORMED))
        return float(name_score), float(face_score)

    def _scan_target(
        self,
        frame: np.ndarray,
        card_key: str,
        name_key: str,
        face_key: Optional[str],
        roi: Tuple[float, float, float, float],
        th_card: float,
        th_high: float,
        th_name: float,
        th_face: float,
        use_face: bool,
        scales: Tuple[float, ...],
    ) -> Tuple[Optional[MatchResult], float, float, MatchResult]:
        """逐倍率联合校验：避免错位倍率的高整卡分挤掉真正对齐（名字命中）的倍率"""
        best_pass: Optional[MatchResult] = None
        pass_name = pass_face = 0.0
        best_any: Optional[MatchResult] = None
        any_name = any_face = 0.0
        for s in scales:
            r = self._match_best(frame, self.get_tpl(card_key, s), roi, th_card, s)
            name, face = self._verify_card(frame, r, name_key, face_key)
            if best_any is None or r.score > best_any.score:
                best_any, any_name, any_face = r, name, face
            if not r.found:
                continue
            passed = r.score >= th_high or name >= th_name or (use_face and face >= th_face)
            if passed and (best_pass is None or r.score > best_pass.score):
                best_pass, pass_name, pass_face = r, name, face
        if best_pass is not None:
            return best_pass, pass_name, pass_face, best_pass
        if best_any is not None:
            return None, any_name, any_face, best_any
        return None, 0.0, 0.0, MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))

    def find_shop_targets(self, frame: np.ndarray) -> List[Tuple[str, str, str, MatchResult]]:
        """扫描商店中全部已启用的目标，返回 [(中文名, 前缀, 类型, 结果)]，类型为 money / stack / item"""
        results: List[Tuple[str, str, str, MatchResult]] = []
        debug_parts: List[str] = []

        if self.config.enable_shihuaiya:
            sh_scales = self._scales_for_key("sh_card", is_new_tpl=False, factors=SCALES_CARD)
            res, sh_name, sh_face, sh_ref = self._scan_target(
                frame, "sh_card", "sh_name", "sh_face", ROI_SHOP_SH,
                THRESH_SH_CARD, THRESH_SH_CARD_HIGH, THRESH_SH_NAME, THRESH_SH_FACE,
                use_face=True, scales=sh_scales,
            )
            passed = res is not None
            debug_parts.append(
                f"诗怀雅={sh_ref.score:.3f}@{sh_ref.scale:.2f}(名{sh_name:.2f}/绘{sh_face:.2f}{'/命中' if passed else '/否'})"
            )
            if passed:
                results.append(("诗怀雅", "shihuaiya", "money", res))

        for op in self.config.active_operators():
            key = f"stk_card:{op.stem}"
            stk_scales = self._scales_for_key(key, is_new_tpl=True, factors=SCALES_CARD)
            res, n_score, _f, ref = self._scan_target(
                frame, key, f"stk_name:{op.stem}", None, ROI_SHOP_NEW,
                THRESH_STK_CARD, THRESH_STK_CARD_HIGH, THRESH_STK_NAME, 0.0,
                use_face=False, scales=stk_scales,
            )
            passed = res is not None
            debug_parts.append(
                f"{op.name}={ref.score:.3f}@{ref.scale:.2f}(名{n_score:.2f}{'/命中' if passed else '/否'})"
            )
            if passed:
                results.append((op.name, op.stem, "stack", res))

        if self.config.enable_item and self.config.selected_item is not None:
            item_scales = self._scales_for_key("item_card", is_new_tpl=True, factors=SCALES_CARD)
            res, n_score, _f, ref = self._scan_target(
                frame, "item_card", "item_name", None, ROI_SHOP_NEW,
                THRESH_ITEM_CARD, THRESH_ITEM_CARD_HIGH, THRESH_ITEM_NAME, 0.0,
                use_face=False, scales=item_scales,
            )
            passed = res is not None
            item_cn = self.config.selected_item.name
            debug_parts.append(
                f"{item_cn}={ref.score:.3f}@{ref.scale:.2f}(名{n_score:.2f}{'/命中' if passed else '/否'})"
            )
            if passed:
                results.append((item_cn, self.config.selected_item.stem, "item", res))

        self.last_shop_debug = ", ".join(debug_parts)
        return results

    def is_card_still_at(
        self, frame: np.ndarray, box: Tuple[int, int, int, int], key: str, scale: float, threshold: float
    ) -> bool:
        x, y, w, h = box
        pad = max(10, int(10 * scale))
        fh, fw = frame.shape[:2]
        patch = frame[max(0, y - pad):min(fh, y + h + pad), max(0, x - pad):min(fw, x + w + pad)]
        tpl = self.get_tpl(key, scale)
        if patch.shape[0] < tpl.shape[0] or patch.shape[1] < tpl.shape[1]:
            return False
        _, max_val, _, _ = cv2.minMaxLoc(cv2.matchTemplate(patch, tpl, cv2.TM_CCOEFF_NORMED))
        return max_val >= threshold

    def find_refresh_button(self, frame: np.ndarray) -> MatchResult:
        scales = self._scales_for_key("refresh", is_new_tpl=False, factors=(1.0, 0.94, 1.06))
        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            full_res = self._match_best(frame, self.get_tpl("refresh", s), ROI_REFRESH, THRESH_REFRESH, s)
            if full_res.found:
                x, y, w, h = full_res.box
                return MatchResult(True, full_res.score, x + w // 2, y + int(h * 0.68), full_res.box, s)
            bottom_res = self._match_best(frame, self.get_tpl("refresh_bottom", s), ROI_REFRESH, THRESH_REFRESH, s)
            if bottom_res.found:
                return bottom_res
            cand = full_res if full_res.score >= bottom_res.score else bottom_res
            if cand.score > best_res.score:
                best_res = cand
        return best_res

    def find_sell_button(self, frame: np.ndarray) -> MatchResult:
        scales = self._scales_for_key("sell", is_new_tpl=False, factors=SCALES_UI_FACTORS)
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            res = self._match_best(frame, self.get_tpl("sell", s), ROI_FULL, THRESH_SELL, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    def find_bench_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        scales = self._scales_for_key("sh_char", is_new_tpl=False, factors=(1.0, 0.94, 1.06))
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            core_res = self._match_best(frame, self.get_tpl("sh_char_core", s), ROI_BENCH_SH, THRESH_BENCH_SH, s)
            if core_res.found:
                return core_res
            full_res = self._match_best(frame, self.get_tpl("sh_char", s), ROI_BENCH_SH, THRESH_BENCH_SH, s)
            if full_res.found:
                return full_res
            cand = core_res if core_res.score >= full_res.score else full_res
            if cand.score > best.score:
                best = cand
        return best

    def find_bench_stacker(self, frame: np.ndarray, stem: str) -> MatchResult:
        key = f"stk_bench:{stem}"
        scales = self._scales_for_key(key, is_new_tpl=True, factors=(1.0, 0.94, 1.06, 0.88, 1.12))
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            res = self._match_best(frame, self.get_tpl(key, s), ROI_BENCH_STK, THRESH_BENCH_STK, s)
            if res.score > best.score:
                best = res
        return best

    def find_all_coins(self, frame: np.ndarray) -> List[MatchResult]:
        roi, ox, oy = self._crop_roi(frame, ROI_EQUIP)
        candidates: List[MatchResult] = []
        min_dist = max(18, int(25 * self.active_scale))
        for key in ("coin_glow", "coin_normal"):
            s = self._scales_for_key(key, is_new_tpl=False, factors=(1.0,))[0]
            tpl = self.get_tpl(key, s)
            th, tw = tpl.shape[:2]
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= THRESH_COIN)
            for y_local, x_local in zip(ys, xs):
                score = float(res[y_local, x_local])
                gx = ox + int(x_local)
                gy = oy + int(y_local)
                candidates.append(MatchResult(True, score, gx + tw // 2, gy + th // 2, (gx, gy, tw, th), s))
        candidates.sort(key=lambda m: m.score, reverse=True)
        selected: List[MatchResult] = []
        for cand in candidates:
            if all(
                abs(cand.center_x - s.center_x) > min_dist or abs(cand.center_y - s.center_y) > min_dist
                for s in selected
            ):
                selected.append(cand)
        selected.sort(key=lambda m: m.center_x)
        return selected

    def find_item_icon(self, frame: np.ndarray) -> MatchResult:
        scales = self._scales_for_key("item_icon", is_new_tpl=True, factors=(1.0, 0.94, 1.06, 0.88, 1.12))
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            res = self._match_best(frame, self.get_tpl("item_icon", s), ROI_EQUIP, THRESH_ITEM_ICON, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    def find_target_model(self, frame: np.ndarray, dragging: bool = False) -> MatchResult:
        roi = ROI_BOARD_DRAG if dragging else ROI_BOARD
        scales = self._scales_for_key("target_model", is_new_tpl=True, factors=(1.0, 0.94, 1.06, 0.88, 1.12))
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            res = self._match_best(frame, self.get_tpl("target_model", s), roi, THRESH_TARGET_MODEL, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    @staticmethod
    def _restore_full_center(res: MatchResult, crop_ratio: Tuple[float, float, float, float]) -> MatchResult:
        bx, by, bw, bh = res.box
        x0, y0, x1, y1 = crop_ratio
        full_w = bw / (x1 - x0)
        full_h = bh / (y1 - y0)
        full_x = bx - full_w * x0
        full_y = by - full_h * y0
        cx = int(round(full_x + full_w * 0.50))
        cy = int(round(full_y + full_h * 0.50))
        return MatchResult(
            res.found, res.score, cx, cy,
            (int(round(full_x)), int(round(full_y)), int(round(full_w)), int(round(full_h))),
            res.scale,
        )

    def find_bench_shihuaiya_while_dragging(self, frame: np.ndarray) -> MatchResult:
        candidate_scales: List[float] = []
        if self._last_drag_scale is not None:
            candidate_scales.append(self._last_drag_scale)
        base = 1.0 if self._is_custom.get("sh_drag", False) else self.active_scale
        for factor in (1.0, 0.46, 0.50, 0.85, 1.15, 0.65, 0.42):
            s = round(base * factor, 3)
            if s not in candidate_scales:
                candidate_scales.append(s)

        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        best_tag = "无"
        for s in candidate_scales:
            drag_full = self._match_best(frame, self.get_tpl("sh_drag", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG, s)
            if drag_full.score > best_res.score:
                best_res, best_tag = drag_full, f"绿底整图@{s:.2f}x"
            if drag_full.score >= 0.72:
                self._last_drag_scale = s
                self.last_drag_debug = f"绿底整图@{s:.2f}x"
                return drag_full

            drag_core = self._match_best(frame, self.get_tpl("sh_drag_core", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG, s)
            drag_core_full = self._restore_full_center(drag_core, DRAG_CORE_RATIO)
            if drag_core_full.score > best_res.score:
                best_res, best_tag = drag_core_full, f"绿底核心@{s:.2f}x"
            if drag_core_full.score >= 0.72:
                self._last_drag_scale = s
                self.last_drag_debug = f"绿底核心@{s:.2f}x"
                return drag_core_full

        if best_res.found:
            self.last_drag_debug = best_tag
            return best_res

        bh, bw = self._base["sh_char"].shape[:2]
        static_ratio = (6.0 / bw, 4.0 / bh, max(7, bw - 6) / float(bw), max(5, bh - 8) / float(bh))
        static_thresh = max(THRESH_BENCH_DRAG, 0.62)
        s_fb = 1.0 if self._is_custom.get("sh_char", False) else self.active_scale
        raw_res = self._match_best(frame, self.get_tpl("sh_char_core", s_fb), ROI_BENCH_DRAG, static_thresh, s_fb)
        res = self._restore_full_center(raw_res, static_ratio)
        if res.score > best_res.score:
            best_res, best_tag = res, f"静态兜底@{s_fb:.2f}x"
        if res.found:
            self.last_drag_debug = best_tag
            return res

        self.last_drag_debug = f"{best_tag}(最高分={best_res.score:.3f})"
        return best_res


class GameController:
    """屏幕捕获与模拟器键鼠动作控制器"""

    def __init__(self, win_rect: Tuple[int, int, int, int], stop_ctrl: StopController) -> None:
        self.win_left, self.win_top, self.win_width, self.win_height = win_rect
        self.stop_ctrl = stop_ctrl
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.02

    def capture_window(self) -> np.ndarray:
        self.stop_ctrl.check()
        pil_img = pyautogui.screenshot(
            region=(self.win_left, self.win_top, self.win_width, self.win_height)
        )
        return cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)

    def _to_screen(self, rel_x: int, rel_y: int) -> Tuple[int, int]:
        return self.win_left + rel_x, self.win_top + rel_y

    def click(self, rel_x: int, rel_y: int) -> None:
        self.stop_ctrl.check()
        sx, sy = self._to_screen(rel_x, rel_y)
        pyautogui.moveTo(sx, sy, duration=0.05)
        pyautogui.click(button="left")

    def double_click(self, rel_x: int, rel_y: int) -> None:
        self.stop_ctrl.check()
        sx, sy = self._to_screen(rel_x, rel_y)
        pyautogui.moveTo(sx, sy, duration=0.05)
        pyautogui.click(button="left")
        self.stop_ctrl.sleep(DELAY_DOUBLE_CLICK)
        pyautogui.click(button="left")

    def drag_with_relocate(
        self,
        src_x: int,
        src_y: int,
        locate_fn: Callable[[np.ndarray], MatchResult],
        fallback_dst: Tuple[int, int],
        settle_sec: float,
        drop_ratio: Tuple[float, float],
        log_fn: Callable[[str], None],
        label: str,
        tag_fn: Optional[Callable[[], str]] = None,
    ) -> Tuple[int, int]:
        """按住并轻移触发拖拽画面变动，在按住期间实时二次定位落点后拖入松开"""
        self.stop_ctrl.check()
        sx1, sy1 = self._to_screen(src_x, src_y)
        hold_y = max(self.win_top + 30, sy1 - 20)
        dst_x, dst_y = fallback_dst
        mouse_pressed = False
        try:
            pyautogui.moveTo(sx1, sy1, duration=0.06)
            pyautogui.mouseDown(button="left")
            mouse_pressed = True
            pyautogui.moveTo(sx1, hold_y, duration=0.08)
            self.stop_ctrl.sleep(settle_sec)

            located: Optional[MatchResult] = None
            for _ in range(4):
                drag_frame = self.capture_window()
                res = locate_fn(drag_frame)
                if res.found:
                    located = res
                    break
                self.stop_ctrl.sleep(0.08)

            if located is not None and located.found:
                bx, by, bw, bh = located.box
                dst_x = int(round(bx + bw * drop_ratio[0]))
                dst_y = int(round(by + bh * drop_ratio[1]))
                dx, dy = dst_x - fallback_dst[0], dst_y - fallback_dst[1]
                src_tag = f" | 来源={tag_fn()}" if tag_fn is not None else ""
                log_fn(
                    f"    [二次定位] 拖动中识别到{label}: ({dst_x}, {dst_y})"
                    f"{src_tag} | 置信度={located.score:.3f} | 位移=({dx:+d}, {dy:+d})"
                )
            else:
                extra = f"[{tag_fn()}]" if tag_fn is not None else ""
                log_fn(f"    [二次定位] 拖动中未检出{label}{extra}，回退使用拖前坐标: ({dst_x}, {dst_y})")

            sx2, sy2 = self._to_screen(dst_x, dst_y)
            pyautogui.moveTo(sx2, sy2, duration=0.24)
            self.stop_ctrl.sleep(0.08)
        finally:
            if mouse_pressed:
                pyautogui.mouseUp(button="left")
        return dst_x, dst_y


def _diagnose_frame(
    matcher: UnifiedMatcher,
    config: RunConfig,
    frame: np.ndarray,
    out_path: str,
    title: str,
    log_fn: Callable[[str], None],
) -> None:
    """绘制全部已启用模块 ROI 与命中框并打印详情"""
    vis = frame.copy()
    fh, fw = frame.shape[:2]
    rois = [
        ("SHOP_NEW", ROI_SHOP_NEW, (255, 120, 0)),
        ("REFRESH", ROI_REFRESH, (0, 220, 220)),
        ("EQUIP", ROI_EQUIP, (0, 255, 0)),
        ("BENCH", ROI_BENCH_STK, (255, 0, 255)),
    ]
    if config.enable_shihuaiya:
        rois.append(("SHOP_SH", ROI_SHOP_SH, (255, 180, 0)))
    if config.enable_item:
        rois.append(("BOARD", ROI_BOARD, (200, 120, 255)))
    for label, roi, color in rois:
        x1, y1 = int(fw * roi[0]), int(fh * roi[1])
        x2, y2 = int(fw * roi[2]), int(fh * roi[3])
        cv2.rectangle(vis, (x1, y1), (x2, y2), color, 1)
        cv2.putText(vis, label, (x1 + 4, y1 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

    targets = matcher.find_shop_targets(frame)
    refresh = matcher.find_refresh_button(frame)
    sell = matcher.find_sell_button(frame)

    log_fn(f"=== {title} (画面={fw}x{fh}, active_scale={matcher.active_scale:.3f}) ===")
    log_fn(f"1. 商店目标: {[t[0] for t in targets]} | [{matcher.last_shop_debug}]")
    for cn, _stem, kind, res in targets:
        log_fn(f"   -> {cn}({kind}) 框={res.box} 中心=({res.center_x}, {res.center_y}) 分={res.score:.3f}@{res.scale:.2f}")
    log_fn(f"2. 刷新按钮: found={refresh.found}, score={refresh.score:.3f}@{refresh.scale:.2f}, center=({refresh.center_x}, {refresh.center_y})")
    log_fn(f"3. 出售按钮: found={sell.found}, score={sell.score:.3f}@{sell.scale:.2f}, center=({sell.center_x}, {sell.center_y})")

    draw_items = [(refresh, (0, 255, 255)), (sell, (0, 128, 255))]
    if config.enable_shihuaiya:
        coins = matcher.find_all_coins(frame)
        sh_b = matcher.find_bench_shihuaiya(frame)
        log_fn(f"4. 装备栏金币: count={len(coins)}, details={[(round(c.score, 3), (c.center_x, c.center_y)) for c in coins]}")
        log_fn(f"5. 备战席诗怀雅: found={sh_b.found}, score={sh_b.score:.3f}@{sh_b.scale:.2f}")
        for c in coins:
            draw_items.append((c, (0, 255, 0)))
        draw_items.append((sh_b, (255, 0, 255)))

    for op in config.active_operators():
        r = matcher.find_bench_stacker(frame, op.stem)
        log_fn(f"   备战席[{op.name}]: found={r.found}, score={r.score:.3f}@{r.scale:.2f}")
        draw_items.append((r, (0, 255, 0)))

    if config.enable_item and config.selected_item and config.selected_target:
        icon = matcher.find_item_icon(frame)
        tgt = matcher.find_target_model(frame, dragging=False)
        log_fn(f"   道具图标[{config.selected_item.name}]: found={icon.found}, score={icon.score:.3f}@{icon.scale:.2f}")
        log_fn(f"   目标模型[{config.selected_target.name}]: found={tgt.found}, score={tgt.score:.3f}@{tgt.scale:.2f}")
        draw_items.extend([(icon, (0, 255, 128)), (tgt, (255, 80, 200))])

    for res, col in draw_items:
        if res.found:
            x, y, w, h = res.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), col, 2)
            cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)
    for _cn, _stem, _kind, res in targets:
        x, y, w, h = res.box
        cv2.rectangle(vis, (x, y), (x + w, y + h), (255, 180, 0), 2)
        cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)

    ok, buf = cv2.imencode(".png", vis)
    if ok:
        buf.tofile(out_path)
        log_fn(f"[完成] 已生成标注预览图: {out_path}")


def format_duration(seconds: float) -> str:
    """将秒数格式化为 HH:MM:SS 文本"""
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def run_diagnostic(
    base_dir: str,
    config: RunConfig,
    live: bool,
    log_fn: Callable[[str], None],
) -> None:
    """运行离线参考图自检或实机无操作诊断"""
    t0 = time.monotonic()
    matcher = UnifiedMatcher(base_dir, config, log_fn)
    if live:
        hwnd, win_rect = find_emulator_window(matcher, log_fn)
        activate_window(hwnd)
        time.sleep(0.3)
        pil_img = pyautogui.screenshot(region=win_rect)
        frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
        _diagnose_frame(matcher, config, frame, os.path.join(base_dir, "live_debug.png"), "实机画面即时诊断", log_fn)
    else:
        frame = imread_unicode(os.path.join(base_dir, "游戏截图.png"))
        matcher.calibrate_scale(frame.shape[1], frame.shape[0])
        _diagnose_frame(matcher, config, frame, os.path.join(base_dir, "debug_preview.png"), "离线参考图自检", log_fn)
    log_fn(f"[计时] 本次诊断耗时：{time.monotonic() - t0:.2f}s")


def run_unified_automation(
    base_dir: str,
    config: RunConfig,
    stop_ctrl: StopController,
    log_fn: Callable[[str], None],
    stats_fn: Callable[[Dict[str, int], int, int], None],
    time_stats_fn: Optional[Callable[[float, Dict[str, float]], None]] = None,
) -> str:
    """
    执行统一自动化任务主循环。
    返回退出状态说明字符串（"completed" / "stopped" / "error"）。
    """
    enabled_ops = config.active_operators()
    if not config.enable_shihuaiya and not enabled_ops and not config.enable_item:
        raise ValueError("请至少勾选一项功能（诗怀雅赚钱 / 买卖干员 / 购买道具并使用）！")

    use_alternate = (
        config.strategy_mode == "alternate"
        and config.enable_shihuaiya
        and config.enable_item
        and config.selected_item is not None
    )
    if config.strategy_mode == "alternate" and not use_alternate:
        log_fn("[提示] 严格交替模式需同时勾选“诗怀雅赚钱”和“购买道具”，已自动切换为“同屏全买”模式。")
    elif use_alternate and enabled_ops:
        log_fn("[提示] 严格交替模式仅在【诗怀雅】与【道具】之间交替；已跳过加载勾选的叠层干员（如需一起刷请切至“同屏全买”）。")
        enabled_ops = []

    effective_cfg = RunConfig(
        enable_shihuaiya=config.enable_shihuaiya,
        operators=enabled_ops,
        enable_item=config.enable_item,
        selected_item=config.selected_item,
        selected_target=config.selected_target,
        strategy_mode=config.strategy_mode,
        first_kind=config.first_kind,
        drop_ratio_x=config.drop_ratio_x,
        drop_ratio_y=config.drop_ratio_y,
        cycles=config.cycles,
        max_refresh=config.max_refresh,
        new_tpl_scale_mode=config.new_tpl_scale_mode,
    )

    matcher = UnifiedMatcher(base_dir, effective_cfg, log_fn)
    hwnd, win_rect = find_emulator_window(matcher, log_fn)
    activate_window(hwnd)
    ctrl = GameController(win_rect, stop_ctrl)

    # 初始化统计字典
    counts: Dict[str, int] = {}
    if config.enable_shihuaiya:
        counts["诗怀雅"] = 0
    for op in enabled_ops:
        counts[op.name] = 0
    if config.enable_item and config.selected_item is not None:
        counts[config.selected_item.name] = 0

    total_refresh = 0
    bought_total = 0
    op_durations: Dict[str, List[float]] = {k: [] for k in counts}
    run_start_mono: Optional[float] = None
    start_wall: str = ""

    def _calc_avg_map() -> Dict[str, float]:
        return {k: (sum(vs) / len(vs)) for k, vs in op_durations.items() if vs}

    def _emit_stats() -> None:
        stats_fn(dict(counts), bought_total, total_refresh)
        if time_stats_fn is not None:
            elapsed = (time.monotonic() - run_start_mono) if run_start_mono is not None else 0.0
            time_stats_fn(elapsed, _calc_avg_map())

    def _print_summary() -> None:
        if run_start_mono is None:
            return
        total_sec = time.monotonic() - run_start_mono
        end_wall = time.strftime("%H:%M:%S")
        avg_overall = (total_sec / bought_total) if bought_total > 0 else 0.0
        avg_map = _calc_avg_map()
        log_fn("\n========== 本次运行时间与统计汇总 ==========")
        log_fn(f"  开始时间：{start_wall}  |  结束时间：{end_wall}")
        log_fn(f"  总耗时  ：{format_duration(total_sec)}（{total_sec:.1f} 秒）")
        log_fn(f"  合计处理：{bought_total} 次  |  累计刷新：{total_refresh} 次")
        if bought_total > 0:
            log_fn(f"  平均每轮：{avg_overall:.2f} 秒/次（含刷牌等待）")
        for k, v in counts.items():
            if k in avg_map:
                log_fn(f"    · {k}：{v} 次（单次动作均耗时 {avg_map[k]:.2f}s）")
            else:
                log_fn(f"    · {k}：{v} 次")
        log_fn("============================================")
        if time_stats_fn is not None:
            time_stats_fn(total_sec, avg_map)

    _emit_stats()

    def pick_next_combo(targets: List[Tuple[str, str, str, MatchResult]]):
        money = [t for t in targets if t[2] == "money"]
        if money:
            return money[0]
        return max(targets, key=lambda t: t[3].score)

    def click_sell(cn: str, tx: int, ty: int, frame: np.ndarray) -> None:
        sell_btn = matcher.find_sell_button(frame)
        if not sell_btn.found:
            sell_btn = None
            for _ in range(2):
                log_fn(f"  [出售] 单击备战席 {cn} ({tx}, {ty})...")
                ctrl.click(tx, ty)
                stop_ctrl.sleep(DELAY_AFTER_CLICK_CHAR)
                for _ in range(6):
                    f2 = ctrl.capture_window()
                    r = matcher.find_sell_button(f2)
                    if r.found:
                        sell_btn = r
                        break
                    stop_ctrl.sleep(0.15)
                if sell_btn is not None:
                    break
        if sell_btn is None or not sell_btn.found:
            raise RuntimeError(f"单击 {cn} 后未检测到“出售”按钮（chushou.png），已安全停止。")
        log_fn(f"  [出售] 点击出售按钮（置信度={sell_btn.score:.3f}, 坐标=({sell_btn.center_x}, {sell_btn.center_y})）")
        ctrl.click(sell_btn.center_x, sell_btn.center_y)
        stop_ctrl.sleep(DELAY_AFTER_SELL)

    def ensure_bought(cn: str, card_key: str, res: MatchResult, strict_raise: bool = True) -> bool:
        ctrl.double_click(res.center_x, res.center_y)
        stop_ctrl.sleep(DELAY_AFTER_BUY_CHECK)
        frame = ctrl.capture_window()
        th = THRESH_SH_CARD if card_key == "sh_card" else THRESH_STK_CARD
        if matcher.is_card_still_at(frame, res.box, card_key, res.scale, th):
            log_fn(f"  [提示] {cn} 原卡位仍在，补充双击一次...")
            ctrl.double_click(res.center_x, res.center_y)
            stop_ctrl.sleep(DELAY_AFTER_BUY_CHECK)
            frame = ctrl.capture_window()
            if matcher.is_card_still_at(frame, res.box, card_key, res.scale, th):
                if strict_raise:
                    raise RuntimeError(f"双击 {cn} 后卡牌未被买下，可能是部署费用不足或备战席已满，已安全停止。")
                return False
        return True

    def process_money(res: MatchResult) -> float:
        t_op = time.monotonic()
        ensure_bought("诗怀雅", "sh_card", res, strict_raise=True)
        log_fn("  [定位] 等待诗怀雅落位及金币合成动画完成...")
        stop_ctrl.sleep(DELAY_COIN_SYNTHESIS)

        char_res: Optional[MatchResult] = None
        for _ in range(BENCH_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_bench_shihuaiya(frame)
            if r.found:
                char_res = r
                break
            stop_ctrl.sleep(0.2)
        if char_res is None:
            raise RuntimeError("买下诗怀雅后未能在备战席识别到她（可能被遮挡或备战席已满）。")
        log_fn(f"  [备战席] 定位到诗怀雅（置信度={char_res.score:.3f}, 坐标=({char_res.center_x}, {char_res.center_y})）")

        drag_count = 0
        stagnant_count = 0
        last_coin_pos: Optional[Tuple[int, int]] = None
        while drag_count < MAX_COIN_DRAG:
            frame = ctrl.capture_window()
            coins = matcher.find_all_coins(frame)
            if not coins:
                if drag_count == 0:
                    stop_ctrl.sleep(0.4)
                    frame = ctrl.capture_window()
                    coins = matcher.find_all_coins(frame)
                if not coins:
                    log_fn(f"  [金币] 装备栏所有金币已使用完毕（本轮共拖动 {drag_count} 次）。")
                    break
            coin = coins[0]
            cur_pos = (coin.center_x, coin.center_y)
            if last_coin_pos and abs(cur_pos[0] - last_coin_pos[0]) <= 6 and abs(cur_pos[1] - last_coin_pos[1]) <= 6:
                stagnant_count += 1
                if stagnant_count >= 4:
                    raise RuntimeError("同一位置金币连续多次拖动未消耗，已安全停止。")
            else:
                stagnant_count = 0
            last_coin_pos = cur_pos
            drag_count += 1
            log_fn(f"  [拖金币] 第 {drag_count} 次（剩余可见={len(coins)}）：拾取 ({coin.center_x}, {coin.center_y}) 分={coin.score:.3f}")
            ctrl.drag_with_relocate(
                coin.center_x, coin.center_y,
                matcher.find_bench_shihuaiya_while_dragging,
                (char_res.center_x, char_res.center_y),
                DELAY_DRAG_SETTLE, (0.50, 0.50), log_fn, "诗怀雅",
                tag_fn=lambda: matcher.last_drag_debug,
            )
            stop_ctrl.sleep(DELAY_AFTER_DRAG)

        latest: Optional[MatchResult] = None
        for _ in range(5):
            frame = ctrl.capture_window()
            r = matcher.find_bench_shihuaiya(frame)
            if r.found:
                latest = r
                break
            stop_ctrl.sleep(0.15)
        tx = latest.center_x if latest is not None else char_res.center_x
        ty = latest.center_y if latest is not None else char_res.center_y
        click_sell("诗怀雅", tx, ty, frame)
        cost = time.monotonic() - t_op
        log_fn(f"  [完成] 已买入并出售 诗怀雅（动作耗时 {cost:.1f}s）")
        return cost

    def process_stack(cn: str, stem: str, res: MatchResult) -> float:
        t_op = time.monotonic()
        ensure_bought(cn, f"stk_card:{stem}", res, strict_raise=True)
        stop_ctrl.sleep(DELAY_AFTER_BUY_STK)
        bench_res: Optional[MatchResult] = None
        for _ in range(BENCH_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_bench_stacker(frame, stem)
            if r.found:
                bench_res = r
                break
            stop_ctrl.sleep(0.2)
        if bench_res is None:
            raise RuntimeError(f"买下 {cn} 后未能在备战席识别到（可能费用不足/备战席已满/模板不匹配）。")
        log_fn(f"  [备战席] 定位到 {cn}（置信度={bench_res.score:.3f}, 坐标=({bench_res.center_x}, {bench_res.center_y})）")
        click_sell(cn, bench_res.center_x, bench_res.center_y, frame)
        cost = time.monotonic() - t_op
        log_fn(f"  [完成] 已买入并出售 {cn}（动作耗时 {cost:.1f}s）")
        return cost

    def process_item(cn: str, res: MatchResult) -> Optional[float]:
        t_op = time.monotonic()
        assert config.selected_item is not None and config.selected_target is not None
        tgt_name = config.selected_target.name
        if not ensure_bought(cn, "item_card", res, strict_raise=False):
            log_fn(f"  [警告] 双击 {cn} 后卡牌仍在（可能费用不足），跳过本次。")
            return None

        log_fn(f"  [定位] 等待 {cn} 进入装备栏...")
        stop_ctrl.sleep(DELAY_ITEM_SETTLE)
        icon_res: Optional[MatchResult] = None
        for _ in range(ITEM_ICON_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_item_icon(frame)
            if r.found:
                icon_res = r
                break
            stop_ctrl.sleep(0.2)
        if icon_res is None:
            raise RuntimeError(f"买入 {cn} 后未能在装备栏识别到小图标（{config.selected_item.stem}1.png），已安全停止。")
        log_fn(f"  [装备栏] 定位到 {cn} 图标（置信度={icon_res.score:.3f}@{icon_res.scale:.2f}, 坐标=({icon_res.center_x}, {icon_res.center_y})）")

        tgt_res: Optional[MatchResult] = None
        for _ in range(TARGET_MODEL_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_target_model(frame, dragging=False)
            if r.found:
                tgt_res = r
                break
            stop_ctrl.sleep(0.2)
        if tgt_res is None:
            raise RuntimeError(f"未能在战场识别到 {tgt_name} 模型（{config.selected_target.stem}.png），已安全停止。")
        log_fn(f"  [战场] 定位到 {tgt_name}（置信度={tgt_res.score:.3f}@{tgt_res.scale:.2f}, 坐标=({tgt_res.center_x}, {tgt_res.center_y})）")

        bx, by, bw, bh = tgt_res.box
        drop_ratio = (config.drop_ratio_x, config.drop_ratio_y)
        drop_x = int(round(bx + bw * drop_ratio[0]))
        drop_y = int(round(by + bh * drop_ratio[1]))
        log_fn(f"  [拖拽] {cn} ({icon_res.center_x}, {icon_res.center_y}) -> {tgt_name} ({drop_x}, {drop_y})")
        final_x, final_y = ctrl.drag_with_relocate(
            icon_res.center_x, icon_res.center_y,
            lambda f: matcher.find_target_model(f, dragging=True),
            (drop_x, drop_y),
            DELAY_ITEM_DRAG_SETTLE, drop_ratio, log_fn, tgt_name,
        )
        stop_ctrl.sleep(DELAY_AFTER_DRAG)
        cost = time.monotonic() - t_op
        log_fn(f"  [完成] 已买入 {cn} 并拖到 {tgt_name}（落点=({final_x}, {final_y})，动作耗时 {cost:.1f}s）")
        return cost

    def do_refresh(frame: np.ndarray, wait_tip: str, refresh_count: int, miss_streak: int) -> Tuple[int, int]:
        nonlocal total_refresh
        if config.max_refresh > 0 and refresh_count >= config.max_refresh:
            raise RuntimeError(f"已连续刷新 {config.max_refresh} 次仍未出现目标，已安全停止。")
        refresh_btn = matcher.find_refresh_button(frame)
        if not refresh_btn.found:
            miss_streak += 1
            if miss_streak >= 4:
                raise RuntimeError("连续多次未检测到刷新按钮，可能已离开商店界面，已安全停止。")
            log_fn(f"  [等待] 暂未检测到刷新按钮（第 {miss_streak} 次），稍后重试...")
            stop_ctrl.sleep(0.5)
            return refresh_count, miss_streak
        refresh_count += 1
        total_refresh += 1
        _emit_stats()
        log_fn(f"  [刷新] {wait_tip}（{matcher.last_shop_debug}）-> 刷新第 {refresh_count} 次 (按钮分={refresh_btn.score:.3f})")
        ctrl.click(refresh_btn.center_x, refresh_btn.center_y)
        stop_ctrl.sleep(DELAY_AFTER_REFRESH)
        return refresh_count, 0

    mode_desc = "诗怀雅与道具严格交替" if use_alternate else "同屏全买（优先诗怀雅）"
    log_fn(
        f"\n[准备] 模式={mode_desc} | {DELAY_BEFORE_START:.0f} 秒后开始"
        f"{f'，计划处理 {config.cycles} 次' if config.cycles > 0 else '（持续循环，按 F12 急停）'}"
    )

    try:
        stop_ctrl.sleep(DELAY_BEFORE_START)
        run_start_mono = time.monotonic()
        start_wall = time.strftime("%H:%M:%S")
        _emit_stats()

        if use_alternate:
            next_kind = config.first_kind if config.first_kind in ("item", "money") else "item"
            item_fail_streak = 0
            step = 0
            while config.cycles <= 0 or bought_total < config.cycles:
                stop_ctrl.check()
                step += 1
                want_cn = config.selected_item.name if next_kind == "item" else "诗怀雅"
                log_fn(f"---------- 第 {step} 次（本次应买：{want_cn}） ----------")
                found_tuple = None
                refresh_count = 0
                miss_streak = 0
                while found_tuple is None:
                    stop_ctrl.check()
                    frame = ctrl.capture_window()
                    for t in matcher.find_shop_targets(frame):
                        if t[2] == next_kind:
                            found_tuple = t
                            break
                    if found_tuple is None:
                        refresh_count, miss_streak = do_refresh(frame, f"等待【{want_cn}】", refresh_count, miss_streak)

                cn, _stem, kind, res = found_tuple
                log_fn(f"  [发现] {cn} 置信度={res.score:.3f}@{res.scale:.2f} 坐标=({res.center_x}, {res.center_y})")
                if kind == "money":
                    cost = process_money(res)
                    counts[cn] += 1
                    op_durations[cn].append(cost)
                    bought_total += 1
                    next_kind = "item"
                    item_fail_streak = 0
                else:
                    cost = process_item(cn, res)
                    if cost is not None:
                        counts[cn] += 1
                        op_durations[cn].append(cost)
                        bought_total += 1
                        next_kind = "money"
                        item_fail_streak = 0
                    else:
                        item_fail_streak += 1
                        if item_fail_streak >= MAX_ITEM_BUY_FAIL_STREAK:
                            raise RuntimeError(f"连续 {MAX_ITEM_BUY_FAIL_STREAK} 次未能成功买下 {cn}（可能费用不足），已安全停止。")
                _emit_stats()
        else:
            round_no = 0
            while config.cycles <= 0 or bought_total < config.cycles:
                round_no += 1
                log_fn(f"---------- 第 {round_no} 轮 ----------")
                targets: List[Tuple[str, str, str, MatchResult]] = []
                refresh_count = 0
                miss_streak = 0
                while not targets:
                    stop_ctrl.check()
                    frame = ctrl.capture_window()
                    targets = matcher.find_shop_targets(frame)
                    if not targets:
                        refresh_count, miss_streak = do_refresh(frame, "未出现目标", refresh_count, miss_streak)

                while targets and (config.cycles <= 0 or bought_total < config.cycles):
                    stop_ctrl.check()
                    cn, stem, kind, res = pick_next_combo(targets)
                    log_fn(f"  [发现] {cn}({kind}) 置信度={res.score:.3f}@{res.scale:.2f} 坐标=({res.center_x}, {res.center_y})")
                    if kind == "money":
                        cost = process_money(res)
                        counts[cn] += 1
                        op_durations[cn].append(cost)
                        bought_total += 1
                    elif kind == "stack":
                        cost = process_stack(cn, stem, res)
                        counts[cn] += 1
                        op_durations[cn].append(cost)
                        bought_total += 1
                    elif kind == "item":
                        cost = process_item(cn, res)
                        if cost is None:
                            raise RuntimeError(f"双击 {cn} 后未能买下（可能费用不足），已安全停止。")
                        counts[cn] += 1
                        op_durations[cn].append(cost)
                        bought_total += 1
                    _emit_stats()
                    if config.cycles > 0 and bought_total >= config.cycles:
                        break
                    frame = ctrl.capture_window()
                    targets = matcher.find_shop_targets(frame)

        log_fn("\n[完成] 计划处理次数已全部完成！")
        return "completed"
    except StopRequested:
        log_fn("\n[停止] 已按停止指令安全中断。")
        return "stopped"
    except pyautogui.FailSafeException:
        log_fn("\n[停止] 触发屏幕左上角防呆保护，已立即中断。")
        return "stopped"
    except Exception as exc:
        log_fn(f"\n[错误] 脚本暂停运行：{exc}")
        return "error"
    finally:
        _print_summary()
