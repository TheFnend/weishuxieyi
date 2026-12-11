import argparse
import ctypes
import ctypes.wintypes
import os
import sys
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
# 目标完整执行轮数（每轮：刷牌买诗怀雅 -> 拖所有金币给诗怀雅 -> 卖出诗怀雅）
TARGET_CYCLES = 3

# 单轮最大连续刷新次数，防止出现异常时无限空点
MAX_REFRESH_PER_CYCLE = 100

# 全局紧急停止热键（按下后立即中断脚本；也可将鼠标快速移至屏幕左上角触发 PyAutoGUI 安全中断）
STOP_HOTKEY = keyboard.Key.f12

# 基准参考截图尺寸（与“游戏截图.png”及各模板截图对应的分辨率保持一致）
REF_WINDOW_SIZE = (833, 491)

# 模板匹配阈值（取值 0~1，越高越严格）
THRESH_CARD = 0.66          # 牌库诗怀雅整卡阈值（放宽以兼容跨设备抗锯齿/微缩放差异）
THRESH_CARD_HIGH = 0.78     # 整卡极高置信度直通阈值
THRESH_CARD_FACE = 0.63     # 牌库诗怀雅立绘核心区二次校验阈值
THRESH_CARD_NAME = 0.62     # 牌库诗怀雅底部名字备用校验阈值
THRESH_REFRESH = 0.70       # 刷新按钮阈值
THRESH_BENCH_CHAR = 0.56    # 备战席诗怀雅小人核心区阈值（兼容待机动画和光柱）
THRESH_BENCH_DRAG = 0.58    # 拖动金币过程中重新定位诗怀雅的阈值（兼容绿底/缩放变化，拦截杂兵干扰）
THRESH_COIN = 0.65          # 金币（发光/普通）通用识别阈值
THRESH_SELL = 0.72          # 出售按钮阈值

# 拖动绿底核心区裁剪比例：(x0, y0, x1, y1)，用于避开左上角 III 与绿边，并在命中后精准反算整图正中心
DRAG_CORE_RATIO = (0.18, 0.10, 0.92, 0.78)

# 归一化搜索区域 ROI：(x_min, y_min, x_max, y_max)，均相对于游戏窗口宽高
ROI_SHOP = (0.04, 0.66, 0.94, 1.00)     # 底部牌库商店区域（适当放宽防止侧边/底栏偏移漏卡）
ROI_REFRESH = (0.76, 0.54, 1.00, 0.80)  # 右侧刷新按钮区域
ROI_EQUIP = (0.30, 0.49, 0.79, 0.67)    # 备战席上方装备栏区域（金币区）
ROI_BENCH = (0.06, 0.54, 0.84, 0.77)    # 备战席区域（静止态）
ROI_BENCH_DRAG = (0.03, 0.50, 0.90, 0.84)  # 拖动金币时备战席扩大的安全搜索区域（排除战场与底栏干扰）
ROI_FULL = (0.00, 0.00, 1.00, 1.00)     # 全窗口区域（用于寻找弹出位置不固定的出售按钮）

# 动作延迟参数（秒），针对安卓模拟器操作手感调优
DELAY_BEFORE_START = 3.0        # 启动前倒计时
DELAY_AFTER_REFRESH = 0.40      # 点击刷新后等待牌面展开
DELAY_DOUBLE_CLICK = 0.09       # 双击两次点击之间的间隔
DELAY_AFTER_BUY_CHECK = 0.45    # 双击购买后检查牌位是否变空的等待时间
DELAY_COIN_SYNTHESIS = 0.60     # 确认买入后额外等待金币掉落与 2 合 1 发光合成动画
DELAY_DRAG_SETTLE = 0.30        # 按住金币轻移触发拖拽后，等待游戏画面变动及绿底特效显示完成
DELAY_AFTER_DRAG = 0.45         # 拖完松手后等待界面从拖拽态恢复正常及金币吸收完成
DELAY_AFTER_CLICK_CHAR = 0.35   # 单击备战席诗怀雅后等待出售按钮弹出
DELAY_AFTER_SELL = 0.45         # 点击出售按钮后等待卖出结算完成
# ====================================================


@dataclass
class MatchResult:
    """模板匹配结果数据结构"""
    found: bool
    score: float
    center_x: int  # 相对游戏窗口左上角的 X 坐标
    center_y: int  # 相对游戏窗口左上角的 Y 坐标
    box: Tuple[int, int, int, int]  # (x, y, w, h)


class StopRequested(Exception):
    """用户触发急停热键时抛出的中断异常"""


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

    def is_stopped(self) -> bool:
        return self._stop_event.is_set()

    def check(self) -> None:
        """检查是否已触发停止信号，若触发则抛出异常中断当前流程"""
        if self._stop_event.is_set():
            raise StopRequested("用户按下急停热键")

    def sleep(self, seconds: float) -> None:
        """分段休眠，确保等待期间也能秒级响应停止热键"""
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
    """兼容中文路径的 OpenCV 图像读取函数"""
    if not os.path.exists(path):
        raise FileNotFoundError(f"缺少必需的模板图片: {path}")
    data = np.fromfile(path, dtype=np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"无法解码图像文件（格式可能损坏）: {path}")
    return img


def get_window_visible_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """获取去除 Windows 隐形阴影边框后的实际可见窗口矩形 (left, top, width, height)"""
    try:
        rect = ctypes.wintypes.RECT()
        DWMWA_EXTENDED_FRAME_BOUNDS = 9
        res = ctypes.windll.dwmapi.DwmGetWindowAttribute(
            hwnd,
            DWMWA_EXTENDED_FRAME_BOUNDS,
            ctypes.byref(rect),
            ctypes.sizeof(rect),
        )
        if res == 0:
            return rect.left, rect.top, rect.right - rect.left, rect.bottom - rect.top
    except Exception:
        pass

    l, t, r, b = win32gui.GetWindowRect(hwnd)
    return l, t, r - l, b - t


def locate_region_by_refresh_vision(matcher: "ImageMatcher") -> Optional[Tuple[int, int, int, int]]:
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


def find_emulator_window(matcher: "ImageMatcher") -> Tuple[int, Tuple[int, int, int, int]]:
    """查找 MuMu 模拟器窗口并返回 (hwnd, (left, top, width, height))，失败时尝试视觉反推"""
    candidates: List[Tuple[int, str, Tuple[int, int, int, int]]] = []

    def _enum_cb(hwnd: int, _) -> None:
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd) or ""
        if any(kw in title for kw in ("MuMu", "明日方舟")):
            rect = get_window_visible_rect(hwnd)
            # 过滤掉极小的辅助悬浮窗或状态栏窗口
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
            "未找到可见的 MuMu 模拟器或《明日方舟》商店界面！\n"
            "请确认：1) 模拟器已打开且未最小化、画面停留在商店页面；2) 若模拟器和脚本权限不同，请以管理员身份运行终端。"
        )

    # 优先选择标题含“MuMu”的主窗口，其次选面积最大的候选窗口
    candidates.sort(key=lambda item: ("MuMu" in item[1], item[2][2] * item[2][3]), reverse=True)
    hwnd, title, rect = candidates[0]

    # 如果窗口被最小化则恢复
    if win32gui.IsIconic(hwnd):
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        time.sleep(0.3)
        rect = get_window_visible_rect(hwnd)

    print(f"[窗口] 已锁定目标窗口: '{title}' | 位置=({rect[0]}, {rect[1]}) 尺寸={rect[2]}x{rect[3]}")
    matcher.calibrate_scale(rect[2], rect[3])
    return hwnd, rect


def activate_window(hwnd: int) -> None:
    """尝试将模拟器窗口置顶激活，防止鼠标点到其他窗口"""
    if hwnd == 0:
        return
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        # Windows 后台进程限制 SetForegroundWindow 时可通过 Alt 键配合解除或忽略
        pass


class ImageMatcher:
    """图像识别核心引擎：负责加载模板、自适应缩放、区域裁剪及多特征防误判匹配"""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.has_custom_images = False
        self.active_scale = 1.0
        self._last_drag_scale: Optional[float] = None
        self._scaled_cache: Dict[Tuple[str, float], np.ndarray] = {}
        self.last_card_debug: str = ""
        self.last_drag_debug: str = ""

        tpl_card = self._load_tpl("shihuaiya.png")
        tpl_refresh = self._load_tpl("shuaxin.png")
        tpl_char = self._load_tpl("shihuaiya1.png")
        custom_drag = os.path.join(self.base_dir, "local_images", "shihuaiya_drag.png")
        custom_char = os.path.join(self.base_dir, "local_images", "shihuaiya1.png")
        if os.path.exists(custom_drag):
            tpl_char_drag = self._load_tpl("shihuaiya_drag.png")
        elif os.path.exists(custom_char):
            tpl_char_drag = tpl_char
        else:
            tpl_char_drag = self._load_tpl("shihuaiya_drag.png", fallback="shihuaiya1.png")
        tpl_coin_glow = self._load_tpl("faguangjinbi.png")
        tpl_coin_normal = self._load_tpl("putongjinbi.png")
        tpl_sell = self._load_tpl("chushou.png")

        # 构建局部关键特征子模板，提升跨设备渲染/抗锯齿/动态角标下的识别稳定性
        rh, rw = tpl_refresh.shape[:2]
        tpl_refresh_bottom = tpl_refresh[min(14, rh // 2):, :]

        ch, cw = tpl_card.shape[:2]
        # 诗怀雅右上角立绘核心脸部（排除高光背景、顶部费率变化及底字模糊影响）
        tpl_card_face = tpl_card[int(ch * 0.12):int(ch * 0.61), int(cw * 0.47):int(cw * 0.97)]
        # 诗怀雅卡牌底部名字区“诗怀雅”
        tpl_card_name = tpl_card[int(ch * 0.82):int(ch * 0.97), int(cw * 0.20):int(cw * 0.74)]

        bh, bw = tpl_char.shape[:2]
        # 备战席静止态 Q 版诗怀雅核心主体区域（裁掉外围木地板）
        tpl_char_core = tpl_char[4:max(5, bh - 8), 6:max(7, bw - 6)]

        dh, dw = tpl_char_drag.shape[:2]
        # 拖动状态绿底小人纯人物核心区（避开左上角 III 徽标和四周亮绿色底边）
        x0, y0, x1, y1 = DRAG_CORE_RATIO
        tpl_char_drag_core = tpl_char_drag[
            int(dh * y0):max(int(dh * y0) + 8, int(dh * y1)),
            int(dw * x0):max(int(dw * x0) + 8, int(dw * x1)),
        ]

        self._base_tpls: Dict[str, np.ndarray] = {
            "card": tpl_card,
            "card_face": tpl_card_face,
            "card_name": tpl_card_name,
            "refresh": tpl_refresh,
            "refresh_bottom": tpl_refresh_bottom,
            "char": tpl_char,
            "char_core": tpl_char_core,
            "char_drag": tpl_char_drag,
            "char_drag_core": tpl_char_drag_core,
            "coin_glow": tpl_coin_glow,
            "coin_normal": tpl_coin_normal,
            "sell": tpl_sell,
        }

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

        # 扣除大约 32px 的顶部标题栏，计算游戏画面内容区域缩放比例
        scale_h = max(0.4, (win_height - 32) / float(REF_WINDOW_SIZE[1] - 32))
        scale_w = max(0.4, win_width / float(REF_WINDOW_SIZE[0]))
        if abs(scale_h - scale_w) <= 0.08:
            self.active_scale = (scale_h + scale_w) / 2.0
        else:
            # 若侧边栏较宽导致宽高比变化，优先采用高度比例（桌面模拟器工具栏多在侧边）
            self.active_scale = scale_h

        print(
            f"[缩放] 检测到窗口尺寸 {win_width}x{win_height} 与基准 {REF_WINDOW_SIZE[0]}x{REF_WINDOW_SIZE[1]} 不同，"
            f"已自动启用自适应缩放倍率 scale={self.active_scale:.3f}"
        )

    def get_tpl(self, key: str, scale: Optional[float] = None) -> np.ndarray:
        """按指定缩放倍率获取模板并缓存结果"""
        s = self.active_scale if scale is None else scale
        s_key = round(s, 3)
        if abs(s_key - 1.0) < 0.015:
            return self._base_tpls[key]

        cache_key = (key, s_key)
        if cache_key not in self._scaled_cache:
            base = self._base_tpls[key]
            nw = max(4, int(round(base.shape[1] * s_key)))
            nh = max(4, int(round(base.shape[0] * s_key)))
            interp = cv2.INTER_AREA if s_key < 1.0 else cv2.INTER_CUBIC
            self._scaled_cache[cache_key] = cv2.resize(base, (nw, nh), interpolation=interp)
        return self._scaled_cache[cache_key]

    @staticmethod
    def _crop_roi(frame: np.ndarray, roi_norm: Tuple[float, float, float, float]) -> Tuple[np.ndarray, int, int]:
        """根据归一化比例裁剪 ROI 子图，返回 (子图, 偏移x, 偏移y)"""
        fh, fw = frame.shape[:2]
        x1 = max(0, int(fw * roi_norm[0]))
        y1 = max(0, int(fh * roi_norm[1]))
        x2 = min(fw, int(fw * roi_norm[2]))
        y2 = min(fh, int(fh * roi_norm[3]))
        return frame[y1:y2, x1:x2], x1, y1

    @staticmethod
    def _match_best(
        frame: np.ndarray,
        template: np.ndarray,
        roi_norm: Tuple[float, float, float, float],
        threshold: float,
    ) -> MatchResult:
        """在指定 ROI 内寻找单一最佳模板匹配位置"""
        roi, ox, oy = ImageMatcher._crop_roi(frame, roi_norm)
        th, tw = template.shape[:2]
        if roi.shape[0] < th or roi.shape[1] < tw:
            return MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))

        res = cv2.matchTemplate(roi, template, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        x = ox + int(max_loc[0])
        y = oy + int(max_loc[1])
        cx = x + tw // 2
        cy = y + th // 2
        return MatchResult(bool(max_val >= threshold), float(max_val), cx, cy, (x, y, tw, th))

    def _eval_shop_card_at_scale(self, frame: np.ndarray, scale: float) -> Tuple[MatchResult, float, float]:
        """在单一缩放倍率下执行牌库诗怀雅的双特征校验，返回 (匹配结果, 立绘分, 名字分)"""
        card_res = self._match_best(frame, self.get_tpl("card", scale), ROI_SHOP, THRESH_CARD)
        x, y, w, h = card_res.box
        pad = max(6, int(8 * scale))
        fx1 = max(0, x - pad)
        fy1 = max(0, y - pad)
        fx2 = min(frame.shape[1], x + w + pad)
        fy2 = min(frame.shape[0], y + h + pad)
        card_patch = frame[fy1:fy2, fx1:fx2]

        face_score = 0.0
        name_score = 0.0
        tpl_face = self.get_tpl("card_face", scale)
        tpl_name = self.get_tpl("card_name", scale)

        if card_patch.shape[0] >= tpl_face.shape[0] and card_patch.shape[1] >= tpl_face.shape[1]:
            _, face_score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(card_patch, tpl_face, cv2.TM_CCOEFF_NORMED))
        if card_patch.shape[0] >= tpl_name.shape[0] and card_patch.shape[1] >= tpl_name.shape[1]:
            _, name_score, _, _ = cv2.minMaxLoc(cv2.matchTemplate(card_patch, tpl_name, cv2.TM_CCOEFF_NORMED))

        # 判据：整卡极高分直通；或整卡达到 THRESH_CARD 且（立绘核心达标 或 名字区达标）
        passed = False
        if card_res.found:
            if card_res.score >= THRESH_CARD_HIGH or face_score >= THRESH_CARD_FACE or name_score >= THRESH_CARD_NAME:
                passed = True

        result = MatchResult(
            passed,
            card_res.score,
            card_res.center_x,
            card_res.center_y,
            card_res.box,
        )
        return result, float(face_score), float(name_score)

    def find_shop_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        """
        在牌库区域寻找诗怀雅卡牌。
        支持当前尺度优先匹配 + 跨设备微调倍率自动校准（防止窗口边界/侧边栏轻微缩放导致漏买）。
        """
        scales = [self.active_scale]
        if not self.has_custom_images:
            for factor in (0.94, 1.06, 0.88, 1.12):
                scales.append(self.active_scale * factor)

        best_fail: Optional[Tuple[MatchResult, float, float]] = None
        for idx, s in enumerate(scales):
            res, f_score, n_score = self._eval_shop_card_at_scale(frame, s)
            if res.found:
                if idx > 0:
                    print(f"  [校准] 牌库匹配触发倍率微调：{self.active_scale:.3f} -> {s:.3f}")
                    self.active_scale = s
                self.last_card_debug = f"整卡={res.score:.3f}, 立绘={f_score:.3f}, 名字={n_score:.3f}, 倍率={s:.2f}"
                return res

            if best_fail is None or res.score > best_fail[0].score:
                best_fail = (res, f_score, n_score)

            # 如果主倍率最高分都远低于 0.48（说明根本没有相似干员，纯刷新的普通回合），没必要多尺度重扫
            if idx == 0 and res.score < 0.45:
                break

        fail_res, f_score, n_score = best_fail  # type: ignore[misc]
        self.last_card_debug = (
            f"整卡={fail_res.score:.3f}, 立绘={f_score:.3f}, 名字={n_score:.3f}, 倍率={self.active_scale:.2f}"
        )
        return fail_res

    def is_card_still_at(self, frame: np.ndarray, box: Tuple[int, int, int, int]) -> bool:
        """检查刚才点击的牌库卡位是否依然存在诗怀雅（用于判断双击购买是否成功）"""
        x, y, w, h = box
        pad = max(10, int(10 * self.active_scale))
        x1 = max(0, x - pad)
        y1 = max(0, y - pad)
        x2 = min(frame.shape[1], x + w + pad)
        y2 = min(frame.shape[0], y + h + pad)
        patch = frame[y1:y2, x1:x2]
        tpl_card = self.get_tpl("card")
        th, tw = tpl_card.shape[:2]
        if patch.shape[0] < th or patch.shape[1] < tw:
            return False
        res = cv2.matchTemplate(patch, tpl_card, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        return max_val >= THRESH_CARD

    def find_refresh_button(self, frame: np.ndarray) -> MatchResult:
        """查找刷新按钮：优先当前倍率整图匹配，其次下半部纯按钮区，再其次微调倍率"""
        scales = [self.active_scale]
        if not self.has_custom_images:
            scales.extend([self.active_scale * 0.94, self.active_scale * 1.06])

        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for idx, s in enumerate(scales):
            full_res = self._match_best(frame, self.get_tpl("refresh", s), ROI_REFRESH, THRESH_REFRESH)
            if full_res.found:
                if idx > 0:
                    self.active_scale = s
                x, y, w, h = full_res.box
                return MatchResult(True, full_res.score, x + w // 2, y + int(h * 0.68), full_res.box)

            bottom_res = self._match_best(frame, self.get_tpl("refresh_bottom", s), ROI_REFRESH, THRESH_REFRESH)
            if bottom_res.found:
                if idx > 0:
                    self.active_scale = s
                return bottom_res

            best_candidate = full_res if full_res.score >= bottom_res.score else bottom_res
            if best_candidate.score > best_res.score:
                best_res = best_candidate

        return best_res

    def find_bench_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        """在备战席区域查找诗怀雅 Q 版小人（使用主体核心区域提升抗动画干扰能力）"""
        core_res = self._match_best(frame, self.get_tpl("char_core"), ROI_BENCH, THRESH_BENCH_CHAR)
        if core_res.found:
            return core_res
        return self._match_best(frame, self.get_tpl("char"), ROI_BENCH, THRESH_BENCH_CHAR)

    @staticmethod
    def _restore_full_center(
        res: MatchResult,
        crop_ratio: Tuple[float, float, float, float],
    ) -> MatchResult:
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
            res.found,
            res.score,
            cx,
            cy,
            (int(round(full_x)), int(round(full_y)), int(round(full_w)), int(round(full_h))),
        )

    def find_bench_shihuaiya_while_dragging(self, frame: np.ndarray) -> MatchResult:
        """
        在“按住金币拖动导致脚下变亮绿且画面变动”状态下，实时重定位备战席诗怀雅。
        所有子模板命中均自动换算为完整 shihuaiya_drag.png 图片的正中心坐标。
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
            # 1) 完整绿底拖动图匹配（正中心即为整图中心）
            drag_full = self._match_best(frame, self.get_tpl("char_drag", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG)
            if drag_full.score > best_res.score:
                best_res = drag_full
                best_tag = f"绿底整图@{s:.2f}x"
            if drag_full.score >= 0.72:
                self._last_drag_scale = s
                self.last_drag_debug = f"绿底整图@{s:.2f}x"
                return drag_full

            # 2) 纯人物核心区匹配（反算回整张 shihuaiya_drag.png 正中心，避免落偏到头部）
            drag_core = self._match_best(frame, self.get_tpl("char_drag_core", s), ROI_BENCH_DRAG, THRESH_BENCH_DRAG)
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

        # 3) 若绿底图均未命中（比如特殊过渡帧），仅在当前基准倍率做高阈值静态兜底防止微缩杂块误触
        bh, bw = self._base_tpls["char"].shape[:2]
        static_ratio = (6.0 / bw, 4.0 / bh, max(7, bw - 6) / float(bw), max(5, bh - 8) / float(bh))
        static_thresh = max(THRESH_BENCH_DRAG, 0.62)
        raw_res = self._match_best(frame, self.get_tpl("char_core", self.active_scale), ROI_BENCH_DRAG, static_thresh)
        res = self._restore_full_center(raw_res, static_ratio)
        if res.score > best_res.score:
            best_res = res
            best_tag = f"静态兜底@{self.active_scale:.2f}x"
        if res.found:
            self.last_drag_debug = best_tag
            return res

        self.last_drag_debug = f"{best_tag}(最高分={best_res.score:.3f})"
        return best_res

    def find_all_coins(self, frame: np.ndarray) -> List[MatchResult]:
        """
        在装备栏区域同时查找“发光金币”与“普通金币”，
        合并结果后按非极大值抑制（NMS）去重并按 X 坐标从左到右返回。
        """
        roi, ox, oy = self._crop_roi(frame, ROI_EQUIP)
        candidates: List[MatchResult] = []
        min_dist = max(18, int(25 * self.active_scale))

        for key in ("coin_glow", "coin_normal"):
            tpl = self.get_tpl(key)
            th, tw = tpl.shape[:2]
            if roi.shape[0] < th or roi.shape[1] < tw:
                continue
            res = cv2.matchTemplate(roi, tpl, cv2.TM_CCOEFF_NORMED)
            ys, xs = np.where(res >= THRESH_COIN)
            for y_local, x_local in zip(ys, xs):
                score = float(res[y_local, x_local])
                gx = ox + int(x_local)
                gy = oy + int(y_local)
                candidates.append(
                    MatchResult(True, score, gx + tw // 2, gy + th // 2, (gx, gy, tw, th))
                )

        # 按置信度降序执行 NMS 去重（同一个金币格子内仅保留最高分框）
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

    def find_sell_button(self, frame: np.ndarray) -> MatchResult:
        """全窗口查找弹出的“出售”按钮"""
        return self._match_best(frame, self.get_tpl("sell"), ROI_FULL, THRESH_SELL)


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
        """在窗口相对坐标处执行左键单击"""
        self.monitor.check()
        sx, sy = self._to_screen(rel_x, rel_y)
        pyautogui.moveTo(sx, sy, duration=0.05)
        pyautogui.click(button="left")

    def double_click(self, rel_x: int, rel_y: int) -> None:
        """在窗口相对坐标处执行适配模拟器的稳定双击"""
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
        matcher: "ImageMatcher",
        fallback_dst: Tuple[int, int],
    ) -> Tuple[int, int]:
        """
        按住金币并轻移触发拖拽画面变动，在拖动状态下实时截屏重新定位备战席诗怀雅，
        再将其平滑拖入目标位置并松开（全程保障异常时安全释放左键）。
        """
        self.monitor.check()
        sx1, sy1 = self._to_screen(src_x, src_y)
        # 按住后先向上轻移一小段，既触发游戏的拖拽态切换又避开遮挡下方备战席
        hold_y = max(self.win_top + 36, sy1 - 18)

        dst_x, dst_y = fallback_dst
        mouse_pressed = False
        try:
            pyautogui.moveTo(sx1, sy1, duration=0.06)
            pyautogui.mouseDown(button="left")
            mouse_pressed = True

            pyautogui.moveTo(sx1, hold_y, duration=0.07)
            self.monitor.sleep(DELAY_DRAG_SETTLE)

            # 保持按住状态，连续采样最多 4 帧寻找变位后的诗怀雅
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
                    f"    [重定位] 拖动状态识别到诗怀雅中间位置: ({dst_x}, {dst_y}) "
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


def run_automation(base_dir: str, cycles: int) -> None:
    """执行主循环流程"""
    enable_dpi_awareness()
    matcher = ImageMatcher(base_dir)
    hwnd, win_rect = find_emulator_window(matcher)
    activate_window(hwnd)

    monitor = HotkeyMonitor()
    monitor.start()
    ctrl = GameController(win_rect, monitor)

    print(f"\n[准备] 脚本将在 {DELAY_BEFORE_START:.0f} 秒后开始，计划执行 {cycles} 轮操作。")
    print("[提示] 运行期间请勿遮挡模拟器窗口；随时按 F12（或将鼠标甩到屏幕最左上角）可紧急停止！\n")

    try:
        monitor.sleep(DELAY_BEFORE_START)

        for cycle in range(1, cycles + 1):
            print(f"========== 开始第 {cycle}/{cycles} 轮 ==========")

            # -------- 阶段 1：刷牌库直到买到诗怀雅 --------
            bought = False
            refresh_count = 0
            miss_refresh_streak = 0

            while not bought:
                monitor.check()
                frame = ctrl.capture_window()
                card = matcher.find_shop_shihuaiya(frame)

                if card.found:
                    print(f"  [牌库] 发现诗怀雅！(置信度={card.score:.3f}, 坐标=({card.center_x}, {card.center_y})) -> 双击购买")
                    ctrl.double_click(card.center_x, card.center_y)
                    monitor.sleep(DELAY_AFTER_BUY_CHECK)

                    # 校验该卡位是否已成功被买空；若仍在原处尝试补双击一次
                    frame_after = ctrl.capture_window()
                    if matcher.is_card_still_at(frame_after, card.box):
                        print("  [提示] 原卡位仍在，尝试补充双击一次...")
                        ctrl.double_click(card.center_x, card.center_y)
                        monitor.sleep(DELAY_AFTER_BUY_CHECK)
                        frame_after = ctrl.capture_window()
                        if matcher.is_card_still_at(frame_after, card.box):
                            raise RuntimeError(
                                "双击诗怀雅后卡牌未被买下，可能是部署费用不足或备战席已满，已安全停止。"
                            )

                    bought = True
                    break

                # 牌库未出现诗怀雅，点击刷新按钮
                if refresh_count >= MAX_REFRESH_PER_CYCLE:
                    raise RuntimeError(
                        f"本轮已连续刷新 {MAX_REFRESH_PER_CYCLE} 次仍未见到诗怀雅，已安全终止。"
                    )

                refresh_btn = matcher.find_refresh_button(frame)
                if not refresh_btn.found:
                    miss_refresh_streak += 1
                    if miss_refresh_streak >= 4:
                        raise RuntimeError("连续多次未检测到刷新按钮，可能已退出商店界面，已安全停止。")
                    print(f"  [等待] 暂未检测到刷新按钮（第 {miss_refresh_streak} 次），稍后重试...")
                    monitor.sleep(0.5)
                    continue

                miss_refresh_streak = 0
                refresh_count += 1
                print(
                    f"  [刷新] 未见诗怀雅（{matcher.last_card_debug}），"
                    f"点击刷新（第 {refresh_count} 次，按钮分={refresh_btn.score:.3f}）"
                )
                ctrl.click(refresh_btn.center_x, refresh_btn.center_y)
                monitor.sleep(DELAY_AFTER_REFRESH)

            # -------- 阶段 2：在备战席定位诗怀雅，并等待金币合成动画完成 --------
            print("  [定位] 正在等待诗怀雅落位及金币合成动画完成...")
            monitor.sleep(DELAY_COIN_SYNTHESIS)

            char_res: Optional[MatchResult] = None
            for attempt in range(15):  # 最多轮询等待约 3 秒
                frame = ctrl.capture_window()
                res = matcher.find_bench_shihuaiya(frame)
                if res.found:
                    char_res = res
                    break
                monitor.sleep(0.2)

            if char_res is None or not char_res.found:
                raise RuntimeError("买下诗怀雅后未能在备战席识别到她（请检查是否被右侧按钮遮挡或阈值过严）。")

            print(
                f"  [备战席] 定位到诗怀雅！(置信度={char_res.score:.3f}, 坐标=({char_res.center_x}, {char_res.center_y}))"
            )

            # -------- 阶段 3：把装备栏中的所有发光金币与普通金币逐一拖向诗怀雅 --------
            drag_count = 0
            stagnant_count = 0
            last_coin_pos: Optional[Tuple[int, int]] = None

            while drag_count < 10:
                frame = ctrl.capture_window()
                coins = matcher.find_all_coins(frame)
                if not coins:
                    if drag_count == 0:
                        print("  [金币] 装备栏暂未检测到金币，稍等 0.4 秒复检...")
                        monitor.sleep(0.4)
                        frame = ctrl.capture_window()
                        coins = matcher.find_all_coins(frame)
                    if not coins:
                        print(f"  [金币] 装备栏所有金币已全部使用完毕（本轮共拖动 {drag_count} 次）。")
                        break

                target_coin = coins[0]
                cur_pos = (target_coin.center_x, target_coin.center_y)
                if last_coin_pos and abs(cur_pos[0] - last_coin_pos[0]) <= 6 and abs(cur_pos[1] - last_coin_pos[1]) <= 6:
                    stagnant_count += 1
                    if stagnant_count >= 4:
                        raise RuntimeError("同一位置金币连续多次拖动未消耗，为防止卡死已自动停止。")
                else:
                    stagnant_count = 0
                last_coin_pos = cur_pos

                drag_count += 1
                print(
                    f"  [拖金币] 第 {drag_count} 次（剩余可见={len(coins)}）："
                    f"拾取 ({target_coin.center_x}, {target_coin.center_y}) | 得分={target_coin.score:.3f}"
                )
                ctrl.drag_to_dynamic_target(
                    target_coin.center_x,
                    target_coin.center_y,
                    matcher,
                    (char_res.center_x, char_res.center_y),
                )
                monitor.sleep(DELAY_AFTER_DRAG)

            # -------- 阶段 4：单击诗怀雅并点击“出售”按钮卖出 --------
            # 拖拽松手后画面可能刚复位，短轮询刷新静止态下诗怀雅的准确坐标
            latest_char: Optional[MatchResult] = None
            for _ in range(5):
                frame = ctrl.capture_window()
                res = matcher.find_bench_shihuaiya(frame)
                if res.found:
                    latest_char = res
                    break
                monitor.sleep(0.15)

            sell_target_x = latest_char.center_x if latest_char is not None else char_res.center_x
            sell_target_y = latest_char.center_y if latest_char is not None else char_res.center_y

            # 若拖完金币后场上已弹出出售按钮则直接点击，否则单击诗怀雅唤出
            sell_btn: Optional[MatchResult] = matcher.find_sell_button(frame)
            if not sell_btn.found:
                sell_btn = None
                for _ in range(2):
                    print(f"  [卖出] 单击备战席诗怀雅 ({sell_target_x}, {sell_target_y})...")
                    ctrl.click(sell_target_x, sell_target_y)
                    monitor.sleep(DELAY_AFTER_CLICK_CHAR)

                    for _ in range(6):
                        frame = ctrl.capture_window()
                        res = matcher.find_sell_button(frame)
                        if res.found:
                            sell_btn = res
                            break
                        monitor.sleep(0.15)

                    if sell_btn is not None:
                        break

            if sell_btn is None or not sell_btn.found:
                raise RuntimeError("单击诗怀雅后未检测到“出售”按钮（chushou.png），已安全停止。")

            print(f"  [卖出] 发现出售按钮（置信度={sell_btn.score:.3f}, 坐标=({sell_btn.center_x}, {sell_btn.center_y})） -> 点击出售")
            ctrl.click(sell_btn.center_x, sell_btn.center_y)
            monitor.sleep(DELAY_AFTER_SELL)
            print(f"✅ 第 {cycle}/{cycles} 轮执行完成！\n")

        print(f"🎉 全部 {cycles} 轮操作已圆满完成！")

    except StopRequested:
        print("🛑 脚本已按您的热键指令安全中断。")
    except pyautogui.FailSafeException:
        print("🛑 触发 PyAutoGUI 角落防呆保护，脚本已立即中断。")
    except Exception as exc:
        print(f"\n❌ 脚本暂停运行：{exc}")
    finally:
        monitor.stop()


def _diagnose_frame(matcher: ImageMatcher, frame: np.ndarray, out_path: str, title: str) -> None:
    """统一诊断并绘制各搜索区域和命中框（用于离线自检与实机调试）"""
    vis = frame.copy()
    fh, fw = frame.shape[:2]
    roi_styles = [
        ("SHOP", ROI_SHOP, (255, 180, 0)),
        ("REFRESH", ROI_REFRESH, (0, 220, 220)),
        ("EQUIP", ROI_EQUIP, (0, 255, 0)),
        ("BENCH", ROI_BENCH, (255, 0, 255)),
    ]
    for label, roi, color in roi_styles:
        x1, y1 = int(fw * roi[0]), int(fh * roi[1])
        x2, y2 = int(fw * roi[2]), int(fh * roi[3])
        cv2.rectangle(vis, (x1, y1), (x2, y2), color, 1)
        cv2.putText(vis, label, (x1 + 4, y1 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

    card = matcher.find_shop_shihuaiya(frame)
    refresh = matcher.find_refresh_button(frame)
    bench = matcher.find_bench_shihuaiya(frame)
    coins = matcher.find_all_coins(frame)
    sell = matcher.find_sell_button(frame)

    print(f"=== {title} (画面={fw}x{fh}, 倍率={matcher.active_scale:.3f}) ===")
    print(f"1. 牌库诗怀雅: found={card.found}, 详情=[{matcher.last_card_debug}], center=({card.center_x}, {card.center_y})")
    print(f"2. 刷新按钮  : found={refresh.found}, score={refresh.score:.4f}, center=({refresh.center_x}, {refresh.center_y})")
    print(f"3. 备战诗怀雅: found={bench.found}, score={bench.score:.4f}, center=({bench.center_x}, {bench.center_y})")
    print(f"4. 装备栏金币: count={len(coins)}, details={[(round(c.score, 4), (c.center_x, c.center_y)) for c in coins]}")
    print(f"5. 出售按钮  : found={sell.found}, score={sell.score:.4f}, center=({sell.center_x}, {sell.center_y})")

    for res, col in [
        (card, (255, 180, 0)),
        (refresh, (0, 255, 255)),
        (bench, (255, 0, 255)),
        (sell, (0, 128, 255)),
    ]:
        if res.found:
            x, y, w, h = res.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), col, 2)
            cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)

    for c in coins:
        x, y, w, h = c.box
        cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.circle(vis, (c.center_x, c.center_y), 3, (0, 0, 255), -1)

    ok, buf = cv2.imencode(".png", vis)
    if ok:
        buf.tofile(out_path)
        print(f"\n[完成] 已生成标注结果图: {out_path}")


def run_offline_self_test(base_dir: str, screenshot_name: str = "游戏截图.png") -> None:
    """离线诊断模式：在参考截图上测试全部区域识别与置信度"""
    frame = imread_unicode(os.path.join(base_dir, screenshot_name))
    matcher = ImageMatcher(base_dir)
    matcher.calibrate_scale(frame.shape[1], frame.shape[0])
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "debug_preview.png"), "离线图像识别自检结果")


def run_live_diagnostic(base_dir: str) -> None:
    """实机诊断模式：抓取当前运行中的游戏画面，不点击鼠标，仅分析识别情况并保存 live_debug.png"""
    enable_dpi_awareness()
    matcher = ImageMatcher(base_dir)
    hwnd, win_rect = find_emulator_window(matcher)
    activate_window(hwnd)
    time.sleep(0.3)

    pil_img = pyautogui.screenshot(region=win_rect)
    frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "live_debug.png"), "实机画面即时诊断结果")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="明日方舟卫戍协议诗怀雅刷金币自动脚本")
    parser.add_argument("--cycles", type=int, default=TARGET_CYCLES, help="运行轮数，默认 3")
    parser.add_argument("--test", action="store_true", help="使用游戏截图.png运行离线识别检测")
    parser.add_argument("--live-test", action="store_true", help="抓取当前实机游戏窗口画面进行无操作识别诊断")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if args.test:
        run_offline_self_test(script_dir)
    elif args.live_test:
        run_live_diagnostic(script_dir)
    else:
        run_automation(script_dir, args.cycles)
