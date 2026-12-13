"""
明日方舟·卫戍协议 组合自动脚本（诗怀雅赚钱 + 购买随身身份牌道具）

流程：
  1) 买卖【诗怀雅】赚钱：双击买入 -> 拖光装备栏金币到她身上 -> 单击出售；
  2) 买入【随身身份牌】道具：双击买入 -> 在装备栏定位身份牌小图标 -> 拖到战场【卡涅利安】模型上。

统一循环逻辑（严格交替，一个隔一个）：
  - 永远只买“当前该买的那一种”目标：先身份牌 -> 再诗怀雅 -> 再身份牌，如此循环；
  - 当前该买的种类没出现就刷新，直到它出现；不该买的种类即使出现也不买。

终端实时统计每个目标的处理次数，按 F12 可随时急停。
本脚本参照 auto_combo.py 编写，为独立脚本，不影响原脚本。
"""

import argparse
import ctypes
import ctypes.wintypes
import os
import threading
import time
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
import pyautogui
import win32con
import win32gui
from pynput import keyboard


# ==================== 核心配置区 ====================
# 赚钱干员（诗怀雅）：买入后需先拖光金币再出售
MONEY_OP: Tuple[str, str] = ("诗怀雅", "shihuaiya")
# 道具（随身身份牌）：双击买入后，从装备栏拖到目标角色模型上
ITEM_OP: Tuple[str, str] = ("随身身份牌", "shenfenpai")
ALL_OPS: List[Tuple[str, str]] = [MONEY_OP, ITEM_OP]
# 身份牌要拖到的目标角色模型（卡涅利安），模板为 kanielian.png
TARGET_CHAR: Tuple[str, str] = ("卡涅利安", "kanielian")

# 基准参考尺寸（与原始脚本保持一致）
REF_WINDOW_SIZE = (833, 491)

# ---- 模板匹配阈值（0~1，越高越严格） ----
THRESH_SH_CARD = 0.66        # 诗怀雅整卡定位
THRESH_SH_CARD_HIGH = 0.78   # 诗怀雅整卡极高置信度直通
THRESH_SH_FACE = 0.63        # 诗怀雅立绘核心区校验
THRESH_SH_NAME = 0.62        # 诗怀雅名字区校验
THRESH_ITEM_CARD = 0.60      # 身份牌整卡定位（宽松，仅用于“找到位置”）
THRESH_ITEM_CARD_HIGH = 0.90 # 身份牌整卡极高置信度直通
THRESH_ITEM_NAME = 0.72      # 身份牌名文字区校验（主判据，防相似卡误判）
THRESH_ITEM_ICON = 0.62      # 装备栏中的身份牌小图标（拖拽起点）
THRESH_KANIELIAN = 0.58      # 卡涅利安角色模型（拖拽终点）
THRESH_BENCH_SH = 0.56       # 备战席诗怀雅小人
THRESH_BENCH_DRAG = 0.58     # 拖动金币时重定位诗怀雅
THRESH_COIN = 0.65           # 装备栏金币（发光/普通）
THRESH_REFRESH = 0.70        # 刷新按钮
THRESH_SELL = 0.72           # 出售按钮

# ---- 子区域裁剪比例 (x0, y0, x1, y1)，基于整卡尺寸 ----
SH_FACE_RATIO = (0.47, 0.12, 0.97, 0.61)     # 诗怀雅立绘核心区
SH_NAME_RATIO = (0.20, 0.82, 0.74, 0.97)     # 诗怀雅名字区（自动检测失败时兜底）
ITEM_NAME_RATIO = (0.20, 0.82, 0.80, 0.97)   # 身份牌名字区（自动检测失败时兜底）
DRAG_CORE_RATIO = (0.18, 0.10, 0.92, 0.78)   # 拖动绿底小人核心区
# 身份牌拖到卡涅利安模型上的落点比例：(rx, ry)，相对模型包围盒，(0.5, 0.68)=水平居中、垂直中间偏下
KANIELIAN_DROP_RATIO = (0.5, 0.68)

# ---- 归一化搜索区域 ROI (x_min, y_min, x_max, y_max) ----
ROI_SHOP_SH = (0.04, 0.66, 0.94, 1.00)     # 商店牌库（诗怀雅）
ROI_SHOP_ITEM = (0.03, 0.58, 0.96, 1.00)   # 商店牌库（身份牌道具）
ROI_REFRESH = (0.74, 0.52, 1.00, 0.82)     # 刷新按钮
ROI_EQUIP = (0.30, 0.49, 0.79, 0.67)       # 装备栏金币区（也是身份牌小图标所在区）
ROI_BOARD = (0.00, 0.00, 1.00, 0.52)       # 战场/棋盘区域（卡涅利安角色模型所在）
ROI_BENCH_SH = (0.06, 0.54, 0.84, 0.77)    # 备战席（诗怀雅静止态）
ROI_BENCH_DRAG = (0.03, 0.50, 0.90, 0.84)  # 备战席（拖动态扩大区）
ROI_FULL = (0.00, 0.00, 1.00, 1.00)        # 全窗口（出售按钮位置不定）

# ---- 多倍率候选（相对 active_scale） ----
SCALES_CARD = (1.0, 0.94, 1.06, 0.88, 1.12)
SCALES_UI = (1.0, 0.94, 1.06, 0.8, 1.25, 1.5, 2.0, 0.5)

# 身份牌模板在制作时即为“实机原生尺度”（约为基准窗口的 2 倍），
# 因此其整卡必须用“绝对倍率”匹配，不能再乘 active_scale，否则会被放大到约 2 倍而永远匹配不上。
SCALES_ITEM_ABS = (1.0, 0.94, 1.06, 0.88, 1.12)

# ---- 动作延迟参数（秒） ----
DELAY_BEFORE_START = 3.0
DELAY_AFTER_REFRESH = 0.40
DELAY_DOUBLE_CLICK = 0.09
DELAY_AFTER_BUY_CHECK = 0.45
DELAY_COIN_SYNTHESIS = 0.60
DELAY_DRAG_SETTLE = 0.30
DELAY_AFTER_DRAG = 0.45
DELAY_AFTER_CLICK_CHAR = 0.35
DELAY_AFTER_SELL = 0.45
DELAY_ITEM_SETTLE = 0.50      # 买入身份牌后等待其进入装备栏
DELAY_ITEM_DRAG_SETTLE = 0.28 # 身份牌拖拽按住后稳定等待

# 严格交替的第一个目标种类：先买身份牌，之后与诗怀雅一个隔一个交替。
# "item"=身份牌优先 / "money"=诗怀雅优先
FIRST_TARGET_KIND = "item"

MAX_COIN_DRAG = 10             # 单次诗怀雅最多拖动金币次数
BENCH_POLL_TIMES = 15          # 买入后等待备战席出现干员的最长轮询次数
ITEM_ICON_POLL_TIMES = 12      # 买入身份牌后等待装备栏出现小图标的最长轮询次数
KANIELIAN_POLL_TIMES = 6       # 等待战场卡涅利安模型可辨认的最长轮询次数

# 全局急停热键
STOP_HOTKEY = keyboard.Key.f12
# ====================================================


@dataclass
class MatchResult:
    """模板匹配结果"""
    found: bool
    score: float
    center_x: int
    center_y: int
    box: Tuple[int, int, int, int]  # (x, y, w, h)
    scale: float = 1.0


class StopRequested(Exception):
    """急停热键中断异常"""


class HotkeyMonitor:
    """后台全局热键监听器，用于随时安全中断脚本"""

    def __init__(self, stop_key: keyboard.Key = STOP_HOTKEY) -> None:
        self.stop_key = stop_key
        self._stop_event = threading.Event()
        self._listener: Optional[keyboard.Listener] = None

    def start(self) -> None:
        def _on_press(key) -> None:
            if key == self.stop_key:
                print("\n[热键] 检测到按下 F12，正在安全停止脚本...")
                self._stop_event.set()

        self._listener = keyboard.Listener(on_press=_on_press)
        self._listener.daemon = True
        self._listener.start()

    def stop(self) -> None:
        if self._listener is not None:
            self._listener.stop()
            self._listener = None

    def check(self) -> None:
        if self._stop_event.is_set():
            raise StopRequested("用户按下急停热键")

    def sleep(self, seconds: float) -> None:
        """分段休眠，保证等待期间也能秒级响应急停"""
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
    """兼容中文路径的图像读取"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"缺少必需的模板图片: {path}")
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法解码图像文件: {path}")
    return img


def detect_name_ratio(
    card: np.ndarray,
    fallback: Tuple[float, float, float, float],
) -> Tuple[float, float, float, float]:
    """
    自动检测卡牌底部“名字文字”的紧凑包围盒（白字），返回归一化 (x0, y0, x1, y1)。
    名字是整卡中辨识度最高的部分，裁到纯文字可大幅提升区分度（避免相同的名牌底/图标干扰）。
    检测失败时返回 fallback（调用方提供的固定比例）。
    """
    h, w = card.shape[:2]
    y0, y1 = int(h * 0.82), int(h * 0.97)
    x0, x1 = int(w * 0.20), int(w * 0.80)
    sub = card[y0:y1, x0:x1]
    if sub.size == 0:
        return fallback
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    mask = (gray > 185).astype(np.uint8)  # 名字为亮白字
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
    """获取去除隐形阴影边框后的可见窗口矩形 (left, top, width, height)"""
    try:
        rect = ctypes.wintypes.RECT()
        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
        )
        if res == 0:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return l, t, r - l, b - t


def locate_region_by_refresh_vision(matcher: "Matcher") -> Optional[Tuple[int, int, int, int]]:
    """兜底方案：在全屏截图中定位刷新按钮（支持常见倍率），反推游戏区域坐标"""
    pil_full = pyautogui.screenshot()
    full_bgr = cv2.cvtColor(np.array(pil_full), cv2.COLOR_RGB2BGR)
    fh, fw = full_bgr.shape[:2]

    best_hit: Optional[Tuple[float, float, int, int, int, int]] = None
    # 基准截图中 shuaxin.png 左上角在 (728, 300)，下半部分在 (728, 315)
    for s in (1.0, 1.25, 1.5, 0.8, 1.75):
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
        print(
            f"[窗口] 通过屏幕视觉定位到游戏区域（置信度={max_val:.3f}, 估算倍率={s:.2f}）: "
            f"位置=({win_x}, {win_y}) 尺寸={win_w}x{win_h}"
        )
        return win_x, win_y, win_w, win_h
    return None


def find_emulator_window(matcher: "Matcher") -> Tuple[int, Tuple[int, int, int, int]]:
    """查找 MuMu 模拟器 / 明日方舟窗口，返回 (hwnd, (left, top, width, height))，失败时尝试视觉反推"""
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
        print(f"[提示] 枚举系统窗口受限（{exc}），尝试通过屏幕图像直接定位游戏区域...")

    if not candidates:
        vision_rect = locate_region_by_refresh_vision(matcher)
        if vision_rect is not None:
            return 0, vision_rect
        raise RuntimeError(
            "未找到可见的 MuMu 模拟器或《明日方舟》窗口！\n"
            "请确认：1) 模拟器已打开且未最小化、画面停留在卫戍协议商店页面；"
            "2) 若模拟器与脚本权限不同，请以管理员身份运行终端。"
        )

    candidates.sort(key=lambda item: ("MuMu" in item[1], item[2][2] * item[2][3]), reverse=True)
    hwnd, title, rect = candidates[0]

    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)
        rect = get_window_visible_rect(hwnd)

    print(f"[窗口] 已锁定目标窗口: '{title}' | 位置=({rect[0]}, {rect[1]}) 尺寸={rect[2]}x{rect[3]}")
    matcher.calibrate_scale(rect[2], rect[3])
    return hwnd, rect


def activate_window(hwnd: int) -> None:
    """尝试将模拟器窗口置顶激活"""
    if hwnd == 0:
        return
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass


class Matcher:
    """图像识别引擎：加载诗怀雅 / 身份牌 / 金币 / UI 全部模板，多倍率匹配 + 多特征防误判"""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.has_custom_images = False
        self.active_scale = 1.0
        self._last_drag_scale: Optional[float] = None
        self._cache: Dict[Tuple[str, float], np.ndarray] = {}
        self._base: Dict[str, np.ndarray] = {}
        self.last_shop_debug = ""
        self.last_drag_debug = ""

        # ---------- 诗怀雅模板 ----------
        tpl_sh_card = self._load_tpl("shihuaiya.png")
        tpl_sh_char = self._load_tpl("shihuaiya1.png")
        custom_drag = os.path.join(self.base_dir, "local_images", "shihuaiya_drag.png")
        custom_char = os.path.join(self.base_dir, "local_images", "shihuaiya1.png")
        if os.path.exists(custom_drag):
            tpl_drag = self._load_tpl("shihuaiya_drag.png")
        elif os.path.exists(custom_char):
            tpl_drag = tpl_sh_char
        else:
            tpl_drag = self._load_tpl("shihuaiya_drag.png", fallback="shihuaiya1.png")
        tpl_refresh = self._load_tpl("shuaxin.png")
        tpl_coin_glow = self._load_tpl("faguangjinbi.png")
        tpl_coin_normal = self._load_tpl("putongjinbi.png")
        tpl_sell = self._load_tpl("chushou.png")

        # 诗怀雅卡牌子区域：立绘核心区 + 名字文字区
        ch, cw = tpl_sh_card.shape[:2]
        fx0, fy0, fx1, fy1 = SH_FACE_RATIO
        tpl_sh_face = tpl_sh_card[
            int(ch * fy0):max(int(ch * fy0) + 4, int(ch * fy1)),
            int(cw * fx0):max(int(cw * fx0) + 4, int(cw * fx1)),
        ]
        nx0, ny0, nx1, ny1 = detect_name_ratio(tpl_sh_card, SH_NAME_RATIO)
        tpl_sh_name = tpl_sh_card[
            int(ch * ny0):max(int(ch * ny0) + 4, int(ch * ny1)),
            int(cw * nx0):max(int(cw * nx0) + 4, int(cw * nx1)),
        ]

        # 备战席诗怀雅 Q 版小人核心主体（裁掉外围地板）
        bh, bw = tpl_sh_char.shape[:2]
        tpl_sh_core = tpl_sh_char[4:max(5, bh - 8), 6:max(7, bw - 6)]

        # 拖动态绿底小人纯人物核心区
        dh, dw = tpl_drag.shape[:2]
        dx0, dy0, dx1, dy1 = DRAG_CORE_RATIO
        tpl_drag_core = tpl_drag[
            int(dh * dy0):max(int(dh * dy0) + 8, int(dh * dy1)),
            int(dw * dx0):max(int(dw * dx0) + 8, int(dw * dx1)),
        ]

        # 刷新按钮下半部分（增强对 FREE 角标数字变化的鲁棒性）
        rh, rw = tpl_refresh.shape[:2]
        tpl_refresh_bottom = tpl_refresh[min(14, rh // 2):, :]

        # ---------- 身份牌道具模板 ----------
        tpl_item_card = self._load_tpl(f"{ITEM_OP[1]}.png")
        ich, icw = tpl_item_card.shape[:2]
        inx0, iny0, inx1, iny1 = detect_name_ratio(tpl_item_card, ITEM_NAME_RATIO)
        tpl_item_name = tpl_item_card[
            int(ich * iny0):max(int(ich * iny0) + 4, int(ich * iny1)),
            int(icw * inx0):max(int(icw * inx0) + 4, int(icw * inx1)),
        ]
        # 装备栏拖拽起点：身份牌小图标（<前缀>1.png）
        tpl_item_icon = self._load_tpl(f"{ITEM_OP[1]}1.png")
        # 拖拽终点：目标角色模型（卡涅利安）
        tpl_kanielian = self._load_tpl(f"{TARGET_CHAR[1]}.png")

        self._base.update({
            "sh_card": tpl_sh_card,
            "sh_face": tpl_sh_face,
            "sh_name": tpl_sh_name,
            "sh_char": tpl_sh_char,
            "sh_char_core": tpl_sh_core,
            "sh_drag": tpl_drag,
            "sh_drag_core": tpl_drag_core,
            "refresh": tpl_refresh,
            "refresh_bottom": tpl_refresh_bottom,
            "coin_glow": tpl_coin_glow,
            "coin_normal": tpl_coin_normal,
            "sell": tpl_sell,
            "item_card": tpl_item_card,
            "item_name": tpl_item_name,
            "item_icon": tpl_item_icon,
            "kanielian": tpl_kanielian,
        })

    def _load_tpl(self, filename: str, fallback: Optional[str] = None) -> np.ndarray:
        """优先从 local_images 目录加载自定义模板，方便多设备同步代码时不覆盖各自截图"""
        custom_path = os.path.join(self.base_dir, "local_images", filename)
        if os.path.exists(custom_path):
            self.has_custom_images = True
            print(f"[模板] 使用本地自定义截图: local_images/{filename}")
            return imread_unicode(custom_path)
        default_path = os.path.join(self.base_dir, filename)
        if os.path.exists(default_path):
            return imread_unicode(default_path)
        if fallback is not None:
            return self._load_tpl(fallback)
        return imread_unicode(default_path)

    def calibrate_scale(self, win_width: int, win_height: int) -> None:
        """根据实际游戏窗口尺寸自动计算模板缩放比例（若已使用 local_images 则固定 1.0）"""
        if self.has_custom_images:
            self.active_scale = 1.0
            return
        if abs(win_width - REF_WINDOW_SIZE[0]) <= 12 and abs(win_height - REF_WINDOW_SIZE[1]) <= 12:
            self.active_scale = 1.0
            return
        scale_h = max(0.4, (win_height - 32) / float(REF_WINDOW_SIZE[1] - 32))
        scale_w = max(0.4, win_width / float(REF_WINDOW_SIZE[0]))
        if abs(scale_h - scale_w) <= 0.08:
            self.active_scale = (scale_h + scale_w) / 2.0
        else:
            self.active_scale = scale_h
        print(
            f"[缩放] 检测到窗口尺寸 {win_width}x{win_height} 与基准 {REF_WINDOW_SIZE[0]}x{REF_WINDOW_SIZE[1]} 不同，"
            f"已自动启用自适应缩放倍率 scale={self.active_scale:.3f}"
        )

    def get_tpl(self, key: str, scale: float = 1.0) -> np.ndarray:
        """按缩放倍率获取模板（带缓存）"""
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
        """在指定 ROI 内寻找单一最佳模板匹配位置"""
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
        """
        在整卡命中框附近的补丁内，用“名字区 / 立绘区”子模板二次校验。
        返回 (名字区得分, 立绘区得分)。名字是唯一文字，辨识度最高，主要用于拦截误判。
        """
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
        """
        逐倍率扫描某目标整卡：只要某个倍率下的整卡 / 名字 / 立绘满足任一判据即视为命中。
        关键点 1：必须“逐倍率校验”，而不是“先取整卡最高分、再只校验那个倍率的框”。
                  所有卡牌边框高度相似，错位的倍率也能拿到很高的整卡分，
                  会把真正对齐（名字命中）的倍率挤掉，导致目标永远检不出。
        关键点 2：倍率由调用方给出的绝对倍率列表 scales 决定（见 find_shop_targets）。
        返回 (命中结果或 None, 名字分, 立绘分, 参考最高分结果)。
        """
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
        """
        在商店区域扫描全部目标，返回命中列表 [(中文名, 模板前缀, 类型, 结果)]，类型为 'money' 或 'item'。
        诗怀雅走整卡 / 立绘 / 名字多特征；身份牌走整卡宽松定位 + 名文字区严格校验（防相似卡误判）。
        两者都逐倍率校验，取“能通过判据”的最佳倍率，避免错位倍率挤掉正确倍率。
        """
        results: List[Tuple[str, str, str, MatchResult]] = []
        debug_parts: List[str] = []

        # 诗怀雅：模板为基准尺度，使用相对 active_scale 的倍率
        res, sh_name, sh_face, sh_ref = self._scan_target(
            frame, "sh_card", "sh_name", "sh_face", ROI_SHOP_SH,
            THRESH_SH_CARD, THRESH_SH_CARD_HIGH, THRESH_SH_NAME, THRESH_SH_FACE, use_face=True,
            scales=tuple(round(self.active_scale * f, 3) for f in SCALES_CARD),
        )
        sh_pass = res is not None
        debug_parts.append(
            f"诗怀雅={sh_ref.score:.3f}@{sh_ref.scale:.2f}(名{sh_name:.2f}/绘{sh_face:.2f}{'/命中' if sh_pass else '/否'})"
        )
        if sh_pass:
            results.append((MONEY_OP[0], MONEY_OP[1], "money", res))

        # 身份牌：模板本身即实机尺度，使用绝对倍率（不再乘 active_scale）
        r, n_score, _f_score, ref = self._scan_target(
            frame, "item_card", "item_name", None, ROI_SHOP_ITEM,
            THRESH_ITEM_CARD, THRESH_ITEM_CARD_HIGH, THRESH_ITEM_NAME, 0.0, use_face=False,
            scales=SCALES_ITEM_ABS,
        )
        item_pass = r is not None
        debug_parts.append(
            f"{ITEM_OP[0]}={ref.score:.3f}@{ref.scale:.2f}(名{n_score:.2f}{'/命中' if item_pass else '/否'})"
        )
        if item_pass:
            results.append((ITEM_OP[0], ITEM_OP[1], "item", r))

        self.last_shop_debug = ", ".join(debug_parts)
        return results

    def is_card_still_at(
        self, frame: np.ndarray, box: Tuple[int, int, int, int], key: str, scale: float, threshold: float
    ) -> bool:
        """检查刚才点击的牌库卡位是否依然是目标卡（用于判断双击购买是否成功）"""
        x, y, w, h = box
        pad = max(10, int(10 * scale))
        fh, fw = frame.shape[:2]
        patch = frame[max(0, y - pad):min(fh, y + h + pad), max(0, x - pad):min(fw, x + w + pad)]
        tpl = self.get_tpl(key, scale)
        th, tw = tpl.shape[:2]
        if patch.shape[0] < th or patch.shape[1] < tw:
            return False
        res = cv2.matchTemplate(patch, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        return max_val >= threshold

    def find_bench_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        """在备战席查找诗怀雅 Q 版小人（用主体核心区提升抗动画干扰能力）"""
        s = self.active_scale
        core_res = self._match_best(frame, self.get_tpl("sh_char_core", s), ROI_BENCH_SH, THRESH_BENCH_SH, s)
        if core_res.found:
            return core_res
        return self._match_best(frame, self.get_tpl("sh_char", s), ROI_BENCH_SH, THRESH_BENCH_SH, s)

    def find_refresh_button(self, frame: np.ndarray) -> MatchResult:
        """查找刷新按钮：优先当前倍率整图匹配，其次下半部纯按钮区，再其次微调倍率"""
        factors = [1.0] if self.has_custom_images else [1.0, 0.94, 1.06]
        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for f in factors:
            s = round(self.active_scale * f, 3)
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
        """全窗口查找弹出的“出售”按钮"""
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for f in SCALES_UI:
            s = round(self.active_scale * f, 3)
            res = self._match_best(frame, self.get_tpl("sell", s), ROI_FULL, THRESH_SELL, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    def find_all_coins(self, frame: np.ndarray) -> List[MatchResult]:
        """
        在装备栏区域同时查找“发光金币”与“普通金币”，
        合并后按 NMS 去重并按 X 坐标从左到右返回。
        """
        roi, ox, oy = self._crop_roi(frame, ROI_EQUIP)
        candidates: List[MatchResult] = []
        min_dist = max(18, int(25 * self.active_scale))
        for key in ("coin_glow", "coin_normal"):
            tpl = self.get_tpl(key, self.active_scale)
            th, tw = tpl.shape[:2]
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= THRESH_COIN)
            for y_local, x_local in zip(ys, xs):
                score = float(res[y_local, x_local])
                gx = ox + int(x_local)
                gy = oy + int(y_local)
                candidates.append(MatchResult(True, score, gx + tw // 2, gy + th // 2, (gx, gy, tw, th)))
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
        """
        在装备栏区域查找“随身身份牌”的小图标（shenfenpai1.png），作为拖拽起点。
        该模板为实机原生尺度，使用绝对倍率匹配（不乘 active_scale）。
        """
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in SCALES_ITEM_ABS:
            res = self._match_best(frame, self.get_tpl("item_icon", s), ROI_EQUIP, THRESH_ITEM_ICON, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    def find_kanielian(self, frame: np.ndarray) -> MatchResult:
        """
        在战场/棋盘区域查找目标角色【卡涅利安】的模型（kanielian.png），作为拖拽终点。
        该模板为实机原生尺度，使用绝对倍率匹配（不乘 active_scale）。
        """
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in SCALES_ITEM_ABS:
            res = self._match_best(frame, self.get_tpl("kanielian", s), ROI_BOARD, THRESH_KANIELIAN, s)
            if res.found:
                return res
            if res.score > best.score:
                best = res
        return best

    @staticmethod
    def _restore_full_center(res: MatchResult, crop_ratio: Tuple[float, float, float, float]) -> MatchResult:
        """根据裁剪子框匹配位置反推完整模板图片的精确框和正中心位置"""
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
        )

    def find_bench_shihuaiya_while_dragging(self, frame: np.ndarray) -> MatchResult:
        """
        在“按住金币拖动导致脚下变亮绿”状态下实时重定位备战席诗怀雅，
        所有子模板命中均自动换算为完整 shihuaiya_drag.png 的正中心坐标。
        """
        candidate_scales: List[float] = []
        if self._last_drag_scale is not None:
            candidate_scales.append(self._last_drag_scale)
        for factor in (1.0, 0.46, 0.50, 0.85, 1.15, 0.65, 0.42):
            s = round(self.active_scale * factor, 3)
            if s not in candidate_scales:
                candidate_scales.append(s)

        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        best_tag = "无"
        for s in candidate_scales:
            drag_full = self._match_best(frame, self.get_tpl("sh_drag", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG, s)
            if drag_full.score > best_res.score:
                best_res = drag_full
                best_tag = f"绿底整图@{s:.2f}x"
            if drag_full.score >= 0.72:
                self._last_drag_scale = s
                self.last_drag_debug = f"绿底整图@{s:.2f}x"
                return drag_full

            drag_core = self._match_best(frame, self.get_tpl("sh_drag_core", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG, s)
            drag_core_full = self._restore_full_center(drag_core, DRAG_CORE_RATIO)
            if drag_core_full.score > best_res.score:
                best_res = drag_core_full
                best_tag = f"绿底核心@{s:.2f}x"
            if drag_core_full.score >= 0.72:
                self._last_drag_scale = s
                self.last_drag_debug = f"绿底核心@{s:.2f}x"
                return drag_core_full

        if best_res.found:
            self.last_drag_debug = best_tag
            return best_res

        # 绿底图均未命中时的静态高阈值兜底（防止微缩杂块误触）
        bh, bw = self._base["sh_char"].shape[:2]
        static_ratio = (6.0 / bw, 4.0 / bh, max(7, bw - 6) / float(bw), max(5, bh - 8) / float(bh))
        static_thresh = max(THRESH_BENCH_DRAG, 0.62)
        raw_res = self._match_best(frame, self.get_tpl("sh_char_core", self.active_scale), ROI_BENCH_DRAG, static_thresh, self.active_scale)
        res = self._restore_full_center(raw_res, static_ratio)
        if res.score > best_res.score:
            best_res = res
            best_tag = f"静态兜底@{self.active_scale:.2f}x"
        if res.found:
            self.last_drag_debug = best_tag
            return res

        self.last_drag_debug = f"{best_tag}(最高分={best_res.score:.3f})"
        return best_res


class GameController:
    """屏幕捕获与模拟器键鼠动作控制器"""

    def __init__(self, win_rect: Tuple[int, int, int, int], monitor: HotkeyMonitor) -> None:
        self.win_left, self.win_top, self.win_width, self.win_height = win_rect
        self.monitor = monitor
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.02

    def capture_window(self) -> np.ndarray:
        """截取当前模拟器窗口画面并转为 OpenCV BGR 格式"""
        self.monitor.check()
        pil_img = pyautogui.screenshot(
            region=(self.win_left, self.win_top, self.win_width, self.win_height)
        )
        return cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)

    def _to_screen(self, rel_x: int, rel_y: int) -> Tuple[int, int]:
        return self.win_left + rel_x, self.win_top + rel_y

    def click(self, rel_x: int, rel_y: int) -> None:
        self.monitor.check()
        sx, sy = self._to_screen(rel_x, rel_y)
        pyautogui.moveTo(sx, sy, duration=0.05)
        pyautogui.click(button="left")

    def double_click(self, rel_x: int, rel_y: int) -> None:
        self.monitor.check()
        sx, sy = self._to_screen(rel_x, rel_y)
        pyautogui.moveTo(sx, sy, duration=0.05)
        pyautogui.click(button="left")
        self.monitor.sleep(DELAY_DOUBLE_CLICK)
        pyautogui.click(button="left")

    def drag_to_dynamic_target(
        self,
        src_x: int,
        src_y: int,
        matcher: "Matcher",
        fallback_dst: Tuple[int, int],
    ) -> Tuple[int, int]:
        """
        按住金币并轻移触发拖拽画面变动，在拖动状态下实时截屏重新定位备战席诗怀雅，
        再将其平滑拖入目标位置并松开（全程保障异常时安全释放左键）。
        """
        self.monitor.check()
        sx1, sy1 = self._to_screen(src_x, src_y)
        hold_y = max(self.win_top + 36, sy1 - 18)

        dst_x, dst_y = fallback_dst
        mouse_pressed = False
        try:
            pyautogui.moveTo(sx1, sy1, duration=0.06)
            pyautogui.mouseDown(button="left")
            mouse_pressed = True
            pyautogui.moveTo(sx1, hold_y, duration=0.07)
            self.monitor.sleep(DELAY_DRAG_SETTLE)

            located: Optional[MatchResult] = None
            for _ in range(4):
                drag_frame = self.capture_window()
                res = matcher.find_bench_shihuaiya_while_dragging(drag_frame)
                if res.found:
                    located = res
                    break
                self.monitor.sleep(0.08)

            if located is not None and located.found:
                dst_x, dst_y = located.center_x, located.center_y
                dx, dy = dst_x - fallback_dst[0], dst_y - fallback_dst[1]
                print(
                    f"    [重定位] 拖动中识别到诗怀雅位置: ({dst_x}, {dst_y}) "
                    f"| 来源={matcher.last_drag_debug} | 置信度={located.score:.3f} | 位移=({dx:+d}, {dy:+d})"
                )
            else:
                print(
                    f"    [重定位] 拖动中未检出新坐标[{matcher.last_drag_debug}]，回退使用拖前位置: ({dst_x}, {dst_y})"
                )

            sx2, sy2 = self._to_screen(dst_x, dst_y)
            pyautogui.moveTo(sx2, sy2, duration=0.22)
            self.monitor.sleep(0.06)
        finally:
            if mouse_pressed:
                pyautogui.mouseUp(button="left")
        return dst_x, dst_y

    def drag_to_target(
        self,
        src_x: int,
        src_y: int,
        locate_fn,
        fallback_dst: Tuple[int, int],
        tag: str = "目标",
        drop_ratio: Tuple[float, float] = (0.5, 0.5),
    ) -> Tuple[int, int]:
        """
        从装备栏身份牌小图标按住，触发拖拽态（画面会变化）后，实时截屏“二次定位”终点，
        再平滑拖到最新位置并松开。全程 finally 保障异常时安全释放左键。
        locate_fn: callable(frame) -> MatchResult，用于在拖拽过程中重新识别终点（如卡涅利安模型）。
        drop_ratio: 落点相对模型包围盒的比例 (rx, ry)，(0.5, 0.5) 为正中心，(0.5, 0.68) 为中间偏下。
        返回最终落点坐标。
        """
        self.monitor.check()
        sx1, sy1 = self._to_screen(src_x, src_y)
        dst_x, dst_y = fallback_dst
        mouse_pressed = False
        try:
            pyautogui.moveTo(sx1, sy1, duration=0.06)
            pyautogui.mouseDown(button="left")
            mouse_pressed = True
            # 轻微上移触发拖拽态（画面开始变化），再等待其稳定
            hold_x = sx1
            hold_y = max(self.win_top + 30, sy1 - 20)
            pyautogui.moveTo(hold_x, hold_y, duration=0.08)
            self.monitor.sleep(DELAY_ITEM_DRAG_SETTLE)

            # 拖动中二次定位：画面已变化，重新识别终点最新坐标（按 drop_ratio 取中间偏下落点）
            located: Optional[MatchResult] = None
            for _ in range(4):
                drag_frame = self.capture_window()
                res = locate_fn(drag_frame)
                if res.found:
                    located = res
                    break
                self.monitor.sleep(0.08)

            if located is not None and located.found:
                bx, by, bw, bh = located.box
                dst_x = int(round(bx + bw * drop_ratio[0]))
                dst_y = int(round(by + bh * drop_ratio[1]))
                dx, dy = dst_x - fallback_dst[0], dst_y - fallback_dst[1]
                print(
                    f"    [二次定位] 拖动中重新识别到 {tag} 位置: ({dst_x}, {dst_y}) "
                    f"| 置信度={located.score:.3f} | 位移=({dx:+d}, {dy:+d})"
                )
            else:
                print(f"    [二次定位] 拖动中未重新识别到 {tag}，回退使用初始位置: ({dst_x}, {dst_y})")

            sx2, sy2 = self._to_screen(dst_x, dst_y)
            pyautogui.moveTo(sx2, sy2, duration=0.25)
            self.monitor.sleep(0.10)
        finally:
            if mouse_pressed:
                pyautogui.mouseUp(button="left")
        return dst_x, dst_y


def run_automation(base_dir: str, cycles: int) -> None:
    """执行主循环：只买“当前该买种类”的目标（身份牌/诗怀雅严格一个隔一个），同时统计各目标处理次数"""
    enable_dpi_awareness()
    matcher = Matcher(base_dir)
    hwnd, win_rect = find_emulator_window(matcher)
    activate_window(hwnd)

    monitor = HotkeyMonitor()
    monitor.start()
    ctrl = GameController(win_rect, monitor)

    counts: Dict[str, int] = {cn: 0 for cn, _ in ALL_OPS}
    total_refresh = 0
    bought_total = 0
    target = cycles

    print(f"\n[准备] 脚本将在 {DELAY_BEFORE_START:.0f} 秒后开始"
          f"{'，计划处理 ' + str(cycles) + ' 次' if cycles > 0 else '（持续循环，按 F12 停止）'}。")
    print("[提示] 运行期间请勿遮挡模拟器窗口；随时按 F12（或将鼠标甩到屏幕最左上角）可紧急停止！\n")

    def print_stats() -> None:
        print("\n========== 处理统计 ==========")
        for cn, _ in ALL_OPS:
            tag = "（赚钱）" if cn == MONEY_OP[0] else "（道具）"
            print(f"  {cn}{tag}：{counts[cn]} 次")
        print(f"  合计：{bought_total} 次 | 刷新次数：{total_refresh}")
        print("==============================")

    def click_sell(cn: str, tx: int, ty: int, frame: np.ndarray) -> None:
        """单击备战席干员唤出“出售”按钮并点击出售"""
        sell_btn = matcher.find_sell_button(frame)
        if not sell_btn.found:
            sell_btn = None
            for _ in range(2):
                print(f"  [出售] 单击备战席 {cn} ({tx}, {ty})...")
                ctrl.click(tx, ty)
                monitor.sleep(DELAY_AFTER_CLICK_CHAR)
                for _ in range(6):
                    f2 = ctrl.capture_window()
                    r = matcher.find_sell_button(f2)
                    if r.found:
                        sell_btn = r
                        break
                    monitor.sleep(0.15)
                if sell_btn is not None:
                    break
        if sell_btn is None or not sell_btn.found:
            raise RuntimeError("单击干员后未检测到“出售”按钮（chushou.png），已安全停止。")
        print(f"  [出售] 点击出售按钮（置信度={sell_btn.score:.3f}，坐标=({sell_btn.center_x}, {sell_btn.center_y})）")
        ctrl.click(sell_btn.center_x, sell_btn.center_y)
        monitor.sleep(DELAY_AFTER_SELL)

    def process_money(cn: str, stem: str, res: MatchResult) -> None:
        """诗怀雅赚钱流程：双击购买 -> 拖光金币 -> 单击出售"""
        ctrl.double_click(res.center_x, res.center_y)
        monitor.sleep(DELAY_AFTER_BUY_CHECK)
        frame = ctrl.capture_window()
        if matcher.is_card_still_at(frame, res.box, "sh_card", res.scale, THRESH_SH_CARD):
            print("  [提示] 诗怀雅原卡位仍在，补充双击一次...")
            ctrl.double_click(res.center_x, res.center_y)
            monitor.sleep(DELAY_AFTER_BUY_CHECK)
            frame = ctrl.capture_window()
            if matcher.is_card_still_at(frame, res.box, "sh_card", res.scale, THRESH_SH_CARD):
                raise RuntimeError("双击诗怀雅后卡牌未被买下，可能费用不足或备战席已满，已安全停止。")

        print("  [定位] 等待诗怀雅落位及金币合成动画完成...")
        monitor.sleep(DELAY_COIN_SYNTHESIS)
        char_res: Optional[MatchResult] = None
        for _ in range(BENCH_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_bench_shihuaiya(frame)
            if r.found:
                char_res = r
                break
            monitor.sleep(0.2)
        if char_res is None:
            raise RuntimeError("买下诗怀雅后未能在备战席识别到她（可能备战席已满/被遮挡/阈值过严），已安全停止。")
        print(f"  [备战席] 定位到诗怀雅（置信度={char_res.score:.3f}，坐标=({char_res.center_x}, {char_res.center_y})）")

        # 拖光装备栏所有金币
        drag_count = 0
        stagnant_count = 0
        last_coin_pos: Optional[Tuple[int, int]] = None
        while drag_count < MAX_COIN_DRAG:
            frame = ctrl.capture_window()
            coins = matcher.find_all_coins(frame)
            if not coins:
                if drag_count == 0:
                    monitor.sleep(0.4)
                    frame = ctrl.capture_window()
                    coins = matcher.find_all_coins(frame)
                if not coins:
                    print(f"  [金币] 装备栏所有金币已使用完毕（本轮共拖动 {drag_count} 次）。")
                    break
            coin = coins[0]
            cur_pos = (coin.center_x, coin.center_y)
            if last_coin_pos and abs(cur_pos[0] - last_coin_pos[0]) <= 6 and abs(cur_pos[1] - last_coin_pos[1]) <= 6:
                stagnant_count += 1
                if stagnant_count >= 4:
                    raise RuntimeError("同一位置金币连续多次拖动未消耗，为防止卡死已自动停止。")
            else:
                stagnant_count = 0
            last_coin_pos = cur_pos
            drag_count += 1
            print(f"  [拖金币] 第 {drag_count} 次（剩余可见={len(coins)}）：拾取 ({coin.center_x}, {coin.center_y}) 得分={coin.score:.3f}")
            ctrl.drag_to_dynamic_target(coin.center_x, coin.center_y, matcher, (char_res.center_x, char_res.center_y))
            monitor.sleep(DELAY_AFTER_DRAG)

        # 重新定位诗怀雅后出售
        latest: Optional[MatchResult] = None
        for _ in range(5):
            frame = ctrl.capture_window()
            r = matcher.find_bench_shihuaiya(frame)
            if r.found:
                latest = r
                break
            monitor.sleep(0.15)
        tx = latest.center_x if latest is not None else char_res.center_x
        ty = latest.center_y if latest is not None else char_res.center_y
        click_sell(cn, tx, ty, frame)
        print(f"  [完成] 已买入并出售 {cn}\n")

    def process_item(cn: str, stem: str, res: MatchResult) -> bool:
        """身份牌道具流程：双击买入 -> 装备栏定位身份牌小图标 -> 拖到战场卡涅利安模型上"""
        ctrl.double_click(res.center_x, res.center_y)
        monitor.sleep(DELAY_AFTER_BUY_CHECK)
        frame = ctrl.capture_window()
        if matcher.is_card_still_at(frame, res.box, "item_card", res.scale, THRESH_ITEM_CARD):
            print("  [提示] 身份牌原卡位仍在，补充双击一次...")
            ctrl.double_click(res.center_x, res.center_y)
            monitor.sleep(DELAY_AFTER_BUY_CHECK)
            frame = ctrl.capture_window()
            if matcher.is_card_still_at(frame, res.box, "item_card", res.scale, THRESH_ITEM_CARD):
                print("  [警告] 双击身份牌后卡牌仍在（可能费用不足），跳过本次。\n")
                return False

        # 买入后身份牌以小图标形式进入装备栏（和金币同一排），先等待其出现
        print("  [定位] 等待身份牌进入装备栏...")
        monitor.sleep(DELAY_ITEM_SETTLE)
        icon_res: Optional[MatchResult] = None
        for _ in range(ITEM_ICON_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_item_icon(frame)
            if r.found:
                icon_res = r
                break
            monitor.sleep(0.2)
        if icon_res is None:
            print("  [警告] 未能在装备栏识别到身份牌小图标（shenfenpai1.png），已买入但跳过拖拽。\n")
            return True
        print(f"  [装备栏] 定位到身份牌图标（置信度={icon_res.score:.3f}@{icon_res.scale:.2f}，"
              f"坐标=({icon_res.center_x}, {icon_res.center_y})）")

        # 定位战场上的卡涅利安模型作为拖拽终点
        kan_res: Optional[MatchResult] = None
        for _ in range(KANIELIAN_POLL_TIMES):
            frame = ctrl.capture_window()
            r = matcher.find_kanielian(frame)
            if r.found:
                kan_res = r
                break
            monitor.sleep(0.2)
        if kan_res is None:
            print(f"  [警告] 未能在战场识别到 {TARGET_CHAR[0]} 模型（{TARGET_CHAR[1]}.png），"
                  f"已买入但跳过拖拽。\n")
            return True
        print(f"  [战场] 定位到 {TARGET_CHAR[0]} 模型（置信度={kan_res.score:.3f}@{kan_res.scale:.2f}，"
              f"坐标=({kan_res.center_x}, {kan_res.center_y})）")

        # 预计算落点：模型包围盒“中间偏下”位置（拖前兜底用）
        kbx, kby, kbw, kbh = kan_res.box
        drop_x = int(round(kbx + kbw * KANIELIAN_DROP_RATIO[0]))
        drop_y = int(round(kby + kbh * KANIELIAN_DROP_RATIO[1]))

        # 从装备栏小图标拖到卡涅利安模型上（拖动中画面会变化，做二次定位）
        print(f"  [拖拽] 身份牌 ({icon_res.center_x}, {icon_res.center_y}) "
              f"-> {TARGET_CHAR[0]} 中间偏下 ({drop_x}, {drop_y})")
        final_x, final_y = ctrl.drag_to_target(
            icon_res.center_x, icon_res.center_y,
            matcher.find_kanielian, (drop_x, drop_y),
            tag=TARGET_CHAR[0], drop_ratio=KANIELIAN_DROP_RATIO,
        )
        monitor.sleep(DELAY_AFTER_DRAG)
        print(f"  [完成] 已买入 {cn} 并拖到 {TARGET_CHAR[0]} 上（落点=({final_x}, {final_y})）\n")
        return True

    try:
        monitor.sleep(DELAY_BEFORE_START)
        # 严格交替：始终只买“当前应买种类”的目标，买下后再切换到另一种
        next_kind = FIRST_TARGET_KIND
        step = 0
        miss_refresh_streak = 0
        while target <= 0 or bought_total < target:
            monitor.check()
            step += 1
            step_cn = ITEM_OP[0] if next_kind == "item" else MONEY_OP[0]
            print(f"---------- 第 {step} 次（本次应买：{step_cn}） ----------")

            # 在当前商店里查找“当前应买种类”的目标；其未出现则刷新，直到其出现
            match_meta: Optional[Tuple[str, str, str]] = None
            match_res: Optional[MatchResult] = None
            refresh_count = 0
            while match_res is None:
                monitor.check()
                frame = ctrl.capture_window()
                for cn2, stem2, kind2, res2 in matcher.find_shop_targets(frame):
                    if kind2 == next_kind:
                        match_meta = (cn2, stem2, kind2)
                        match_res = res2
                        break
                if match_res is not None:
                    break

                refresh_btn = matcher.find_refresh_button(frame)
                if not refresh_btn.found:
                    miss_refresh_streak += 1
                    if miss_refresh_streak >= 4:
                        raise RuntimeError("连续多次未检测到刷新按钮，可能已离开商店界面，已安全停止。")
                    print(f"  [等待] 暂未检测到刷新按钮（第 {miss_refresh_streak} 次），稍后重试...")
                    monitor.sleep(0.5)
                    continue

                miss_refresh_streak = 0
                refresh_count += 1
                total_refresh += 1
                print(f"  [刷新] 累计第 {total_refresh} 次（本次第 {refresh_count} 次）"
                      f"等待【{step_cn}】（{matcher.last_shop_debug}），点击刷新"
                      f"（按钮分={refresh_btn.score:.3f}）")
                ctrl.click(refresh_btn.center_x, refresh_btn.center_y)
                monitor.sleep(DELAY_AFTER_REFRESH)

            cn, stem, kind = match_meta
            kind_tag = "赚钱" if kind == "money" else "道具"
            print(f"  [发现] {cn}（{kind_tag}）置信度={match_res.score:.3f}@{match_res.scale:.2f} "
                  f"坐标=({match_res.center_x}, {match_res.center_y})")
            if kind == "money":
                process_money(cn, stem, match_res)
                success = True
            else:
                success = process_item(cn, stem, match_res)
            if success:
                counts[cn] += 1
                bought_total += 1
                # 严格一个隔一个：买下后切换到另一种目标
                next_kind = "money" if next_kind == "item" else "item"

        print("[完成] 计划处理次数已全部完成！")

    except StopRequested:
        print("[停止] 脚本已按热键指令安全中断。")
    except pyautogui.FailSafeException:
        print("[停止] 触发 PyAutoGUI 角落防呆保护，脚本已立即中断。")
    except Exception as exc:
        print(f"\n[错误] 脚本暂停运行：{exc}")
    finally:
        monitor.stop()
        print_stats()


def _diagnose_frame(matcher: Matcher, frame: np.ndarray, out_path: str, title: str) -> None:
    """诊断：绘制各搜索区域与命中框（用于识别调参）"""
    vis = frame.copy()
    fh, fw = frame.shape[:2]
    for label, roi, color in [
        ("SHOP_SH", ROI_SHOP_SH, (255, 180, 0)),
        ("SHOP_ITEM", ROI_SHOP_ITEM, (255, 120, 0)),
        ("REFRESH", ROI_REFRESH, (0, 220, 220)),
        ("EQUIP", ROI_EQUIP, (0, 255, 0)),
        ("BOARD", ROI_BOARD, (200, 120, 255)),
        ("BENCH", ROI_BENCH_SH, (255, 0, 255)),
    ]:
        x1, y1 = int(fw * roi[0]), int(fh * roi[1])
        x2, y2 = int(fw * roi[2]), int(fh * roi[3])
        cv2.rectangle(vis, (x1, y1), (x2, y2), color, 1)
        cv2.putText(vis, label, (x1 + 4, y1 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

    targets = matcher.find_shop_targets(frame)
    refresh = matcher.find_refresh_button(frame)
    sell = matcher.find_sell_button(frame)
    coins = matcher.find_all_coins(frame)
    item_icon = matcher.find_item_icon(frame)
    kan = matcher.find_kanielian(frame)

    print(f"=== {title} (画面={fw}x{fh}, 倍率={matcher.active_scale:.3f}) ===")
    print(f"1. 商店目标: {[t[0] for t in targets]} | 详情=[{matcher.last_shop_debug}]")
    for cn, _stem, kind, res in targets:
        print(f"   -> {cn}({kind}) 框={res.box} 中心=({res.center_x}, {res.center_y}) 分={res.score:.3f}@{res.scale:.2f}")
    print(f"2. 刷新按钮  : found={refresh.found}, score={refresh.score:.3f}@{refresh.scale:.2f}, "
          f"center=({refresh.center_x}, {refresh.center_y})")
    print(f"3. 出售按钮  : found={sell.found}, score={sell.score:.3f}@{sell.scale:.2f}, "
          f"center=({sell.center_x}, {sell.center_y})")
    print(f"4. 装备栏金币: count={len(coins)}, details={[(round(c.score, 3), (c.center_x, c.center_y)) for c in coins]}")
    print(f"5. 身份牌图标: found={item_icon.found}, score={item_icon.score:.3f}@{item_icon.scale:.2f}, "
          f"center=({item_icon.center_x}, {item_icon.center_y})")
    print(f"6. {TARGET_CHAR[0]}模型: found={kan.found}, score={kan.score:.3f}@{kan.scale:.2f}, "
          f"center=({kan.center_x}, {kan.center_y})")
    print("7. 备战席小人检测（仅提示当前画面是否存在）:")
    sh = matcher.find_bench_shihuaiya(frame)
    print(f"   诗怀雅: found={sh.found}, score={sh.score:.3f}@{sh.scale:.2f}")

    for res, col in [(refresh, (0, 255, 255)), (sell, (0, 128, 255)), (item_icon, (0, 255, 128)), (kan, (255, 80, 200))]:
        if res.found:
            x, y, w, h = res.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), col, 2)
    for _cn, _stem, _kind, res in targets:
        x, y, w, h = res.box
        cv2.rectangle(vis, (x, y), (x + w, y + h), (255, 180, 0), 2)
        cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)
    for c in coins:
        x, y, w, h = c.box
        cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)

    ok, buf = cv2.imencode(".png", vis)
    if ok:
        buf.tofile(out_path)
        print(f"\n[完成] 已生成标注结果图: {out_path}")


def run_offline_self_test(base_dir: str, screenshot_name: str = "游戏截图.png") -> None:
    """离线诊断：在参考截图上测试识别（该截图可能不含目标，用于验证脚本可正常运行）"""
    frame = imread_unicode(os.path.join(base_dir, screenshot_name))
    matcher = Matcher(base_dir)
    matcher.calibrate_scale(frame.shape[1], frame.shape[0])
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "debug_preview.png"), "离线图像识别自检结果")


def run_live_diagnostic(base_dir: str) -> None:
    """实机诊断：抓取当前游戏画面分析识别，不点击鼠标，保存 live_debug.png"""
    enable_dpi_awareness()
    matcher = Matcher(base_dir)
    hwnd, win_rect = find_emulator_window(matcher)
    activate_window(hwnd)
    time.sleep(0.3)
    pil_img = pyautogui.screenshot(region=win_rect)
    frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "live_debug.png"), "实机画面即时诊断结果")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="明日方舟卫戍协议 组合脚本（诗怀雅赚钱 + 购买随身身份牌道具）")
    parser.add_argument("--cycles", type=int, default=0,
                        help="总处理次数（含诗怀雅与身份牌），0 表示持续循环直到按 F12（默认 0）")
    parser.add_argument("--test", action="store_true", help="使用游戏截图.png 运行离线识别自检")
    parser.add_argument("--live-test", action="store_true", help="抓取当前实机画面做无操作识别诊断")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if args.test:
        run_offline_self_test(script_dir)
    elif args.live_test:
        run_live_diagnostic(script_dir)
    else:
        run_automation(script_dir, args.cycles)
