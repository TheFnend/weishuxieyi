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
THRESH_CARD = 0.72          # 牌库诗怀雅整卡阈值
THRESH_CARD_NAME = 0.75     # 牌库诗怀雅底部名字区域二次校验阈值（防空弦等干扰）
THRESH_REFRESH = 0.70       # 刷新按钮阈值
THRESH_BENCH_CHAR = 0.56    # 备战席诗怀雅小人核心区阈值（兼容待机动画和光柱）
THRESH_COIN = 0.65          # 金币（发光/普通）通用识别阈值
THRESH_SELL = 0.72          # 出售按钮阈值

# 归一化搜索区域 ROI：(x_min, y_min, x_max, y_max)，均相对于游戏窗口宽高
ROI_SHOP = (0.08, 0.70, 0.90, 1.00)     # 底部牌库商店区域
ROI_REFRESH = (0.78, 0.55, 1.00, 0.78)  # 右侧刷新按钮区域
ROI_EQUIP = (0.32, 0.50, 0.78, 0.66)    # 备战席上方装备栏区域（金币区）
ROI_BENCH = (0.08, 0.55, 0.83, 0.76)    # 备战席区域
ROI_FULL = (0.00, 0.00, 1.00, 1.00)     # 全窗口区域（用于寻找弹出位置不固定的出售按钮）

# 动作延迟参数（秒），针对安卓模拟器操作手感调优
DELAY_BEFORE_START = 3.0        # 启动前倒计时
DELAY_AFTER_REFRESH = 0.40      # 点击刷新后等待牌面展开
DELAY_DOUBLE_CLICK = 0.09       # 双击两次点击之间的间隔
DELAY_AFTER_BUY_CHECK = 0.45    # 双击购买后检查牌位是否变空的等待时间
DELAY_COIN_SYNTHESIS = 0.60     # 确认买入后额外等待金币掉落与 2 合 1 发光合成动画
DELAY_AFTER_DRAG = 0.28         # 拖完一个金币后等待其被吸收/装备栏更新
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
    """兜底方案：在全屏截图中定位刷新按钮，反推 833x491 游戏区域坐标"""
    pil_full = pyautogui.screenshot()
    full_bgr = cv2.cvtColor(np.array(pil_full), cv2.COLOR_RGB2BGR)
    fh, fw = full_bgr.shape[:2]

    # 基准截图中 shuaxin.png 左上角在 (728, 300)，下半部分最佳匹配在 (728, 315)
    for tpl, ref_x, ref_y in (
        (matcher.tpl_refresh, 728, 300),
        (matcher.tpl_refresh_bottom, 728, 315),
    ):
        th, tw = tpl.shape[:2]
        if fh < th or fw < tw:
            continue
        res = cv2.matchTemplate(full_bgr, tpl, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, max_loc = cv2.minMaxLoc(res)
        if max_val >= 0.75:
            win_x = max(0, int(max_loc[0]) - ref_x)
            win_y = max(0, int(max_loc[1]) - ref_y)
            win_w = min(REF_WINDOW_SIZE[0], fw - win_x)
            win_h = min(REF_WINDOW_SIZE[1], fh - win_y)
            print(
                f"[窗口] 通过屏幕视觉定位到游戏区域（刷新按钮置信度={max_val:.3f}）: "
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
    diff_w = abs(rect[2] - REF_WINDOW_SIZE[0])
    diff_h = abs(rect[3] - REF_WINDOW_SIZE[1])
    if diff_w > 25 or diff_h > 25:
        print(
            f"[警告] 当前窗口尺寸 {rect[2]}x{rect[3]} 与截图基准 {REF_WINDOW_SIZE[0]}x{REF_WINDOW_SIZE[1]} "
            f"差异较大，若识别失败请把模拟器窗口调回原截图大小！"
        )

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
    """图像识别核心引擎：负责加载模板、区域裁剪及多特征防误判匹配"""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self.tpl_card = self._load_tpl("shihuaiya.png")
        self.tpl_refresh = self._load_tpl("shuaxin.png")
        self.tpl_char = self._load_tpl("shihuaiya1.png")
        self.tpl_coin_glow = self._load_tpl("faguangjinbi.png")
        self.tpl_coin_normal = self._load_tpl("putongjinbi.png")
        self.tpl_sell = self._load_tpl("chushou.png")

        # 构建局部关键特征子模板，大幅提升复杂背景/动态角标下的识别稳定性
        # 1) 刷新按钮下半部分（裁掉顶部 FREE xN 角标，避免次数变化影响匹配）
        rh, rw = self.tpl_refresh.shape[:2]
        self.tpl_refresh_bottom = self.tpl_refresh[min(14, rh // 2):, :]

        # 2) 诗怀雅卡牌底部文字区域“诗怀雅”（彻底排除与空弦等黄色头发干员的混淆）
        ch, cw = self.tpl_card.shape[:2]
        self.tpl_card_name = self.tpl_card[int(ch * 0.82):int(ch * 0.97), int(cw * 0.20):int(cw * 0.74)]

        # 3) 备战席 Q 版诗怀雅核心主体区域（裁掉外围木地板，增强抗特效与呼吸动画能力）
        bh, bw = self.tpl_char.shape[:2]
        self.tpl_char_core = self.tpl_char[4:max(5, bh - 8), 6:max(7, bw - 6)]

    def _load_tpl(self, filename: str) -> np.ndarray:
        """优先从 local_images 目录加载自定义模板，方便多设备同步代码时不覆盖各自截图"""
        custom_path = os.path.join(self.base_dir, "local_images", filename)
        if os.path.exists(custom_path):
            print(f"[模板] 使用本地自定义截图: local_images/{filename}")
            return imread_unicode(custom_path)
        return imread_unicode(os.path.join(self.base_dir, filename))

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

    def find_shop_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        """
        在牌库区域寻找诗怀雅卡牌。
        采用双保险校验：整卡匹配 >= THRESH_CARD 且卡牌底部“诗怀雅”文字区匹配 >= THRESH_CARD_NAME。
        """
        card_res = self._match_best(frame, self.tpl_card, ROI_SHOP, THRESH_CARD)
        if not card_res.found:
            return card_res

        # 从命中的整卡区域内做文字二次校验，防止相似度较高的其他干员误触发
        x, y, w, h = card_res.box
        pad = 6
        fx1 = max(0, x - pad)
        fy1 = max(0, y - pad)
        fx2 = min(frame.shape[1], x + w + pad)
        fy2 = min(frame.shape[0], y + h + pad)
        card_patch = frame[fy1:fy2, fx1:fx2]

        nh, nw = self.tpl_card_name.shape[:2]
        if card_patch.shape[0] >= nh and card_patch.shape[1] >= nw:
            name_res = cv2.matchTemplate(card_patch, self.tpl_card_name, cv2.TM_CCOEFF_NORMED)
            _, name_score, _, _ = cv2.minMaxLoc(name_res)
            if name_score < THRESH_CARD_NAME:
                return MatchResult(False, float(min(card_res.score, name_score)), 0, 0, (0, 0, 0, 0))

        return card_res

    def is_card_still_at(self, frame: np.ndarray, box: Tuple[int, int, int, int]) -> bool:
        """检查刚才点击的牌库卡位是否依然存在诗怀雅（用于判断双击购买是否成功）"""
        x, y, w, h = box
        pad = 10
        x1 = max(0, x - pad)
        y1 = max(0, y - pad)
        x2 = min(frame.shape[1], x + w + pad)
        y2 = min(frame.shape[0], y + h + pad)
        patch = frame[y1:y2, x1:x2]
        th, tw = self.tpl_card.shape[:2]
        if patch.shape[0] < th or patch.shape[1] < tw:
            return False
        res = cv2.matchTemplate(patch, self.tpl_card, cv2.TM_CCOEFF_NORMED)
        _, max_val, _, _ = cv2.minMaxLoc(res)
        return max_val >= THRESH_CARD

    def find_refresh_button(self, frame: np.ndarray) -> MatchResult:
        """查找刷新按钮：优先整图匹配，若角标数字变化则回退匹配下半部分纯按钮区"""
        full_res = self._match_best(frame, self.tpl_refresh, ROI_REFRESH, THRESH_REFRESH)
        if full_res.found:
            # 将点击点略微下移至按钮文字中心（避开顶部 FREE 标签区域）
            x, y, w, h = full_res.box
            return MatchResult(True, full_res.score, x + w // 2, y + int(h * 0.68), full_res.box)

        bottom_res = self._match_best(frame, self.tpl_refresh_bottom, ROI_REFRESH, THRESH_REFRESH)
        return bottom_res

    def find_bench_shihuaiya(self, frame: np.ndarray) -> MatchResult:
        """在备战席区域查找诗怀雅 Q 版小人（使用主体核心区域提升抗动画干扰能力）"""
        core_res = self._match_best(frame, self.tpl_char_core, ROI_BENCH, THRESH_BENCH_CHAR)
        if core_res.found:
            return core_res
        # 若核心匹配接近阈值，补做一次全图比对兜底
        return self._match_best(frame, self.tpl_char, ROI_BENCH, THRESH_BENCH_CHAR)

    def find_all_coins(self, frame: np.ndarray) -> List[MatchResult]:
        """
        在装备栏区域同时查找“发光金币”与“普通金币”，
        合并结果后按非极大值抑制（NMS）去重并按 X 坐标从左到右返回。
        """
        roi, ox, oy = self._crop_roi(frame, ROI_EQUIP)
        candidates: List[MatchResult] = []

        for tpl in (self.tpl_coin_glow, self.tpl_coin_normal):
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

        # 按置信度降序执行 NMS 去重（同一个金币格子内距离 < 25px 仅保留最高分框）
        candidates.sort(key=lambda m: m.score, reverse=True)
        selected: List[MatchResult] = []
        for cand in candidates:
            if all(
                abs(cand.center_x - s.center_x) > 25 or abs(cand.center_y - s.center_y) > 25
                for s in selected
            ):
                selected.append(cand)

        selected.sort(key=lambda m: m.center_x)
        return selected

    def find_sell_button(self, frame: np.ndarray) -> MatchResult:
        """全窗口查找弹出的“出售”按钮"""
        return self._match_best(frame, self.tpl_sell, ROI_FULL, THRESH_SELL)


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

    def drag(self, src_x: int, src_y: int, dst_x: int, dst_y: int) -> None:
        """将装备栏金币平滑拖拽到备战席诗怀雅身上并松开"""
        self.monitor.check()
        sx1, sy1 = self._to_screen(src_x, src_y)
        sx2, sy2 = self._to_screen(dst_x, dst_y)

        pyautogui.moveTo(sx1, sy1, duration=0.06)
        pyautogui.mouseDown(button="left")
        self.monitor.sleep(0.08)
        pyautogui.moveTo(sx2, sy2, duration=0.25)
        self.monitor.sleep(0.05)
        pyautogui.mouseUp(button="left")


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
                print(f"  [刷新] 未见诗怀雅，点击刷新按钮（第 {refresh_count} 次，置信度={refresh_btn.score:.3f}）")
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

                # 动态更新一次诗怀雅坐标（若当前帧识别不到则沿用上次确认的坐标）
                latest_char = matcher.find_bench_shihuaiya(frame)
                dst_x = latest_char.center_x if latest_char.found else char_res.center_x
                dst_y = latest_char.center_y if latest_char.found else char_res.center_y

                drag_count += 1
                print(
                    f"  [拖金币] 第 {drag_count} 次（剩余可见={len(coins)}）："
                    f"({target_coin.center_x}, {target_coin.center_y}) -> ({dst_x}, {dst_y}) | 得分={target_coin.score:.3f}"
                )
                ctrl.drag(target_coin.center_x, target_coin.center_y, dst_x, dst_y)
                monitor.sleep(DELAY_AFTER_DRAG)

            # -------- 阶段 4：单击诗怀雅并点击“出售”按钮卖出 --------
            frame = ctrl.capture_window()
            latest_char = matcher.find_bench_shihuaiya(frame)
            sell_target_x = latest_char.center_x if latest_char.found else char_res.center_x
            sell_target_y = latest_char.center_y if latest_char.found else char_res.center_y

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


def run_offline_self_test(base_dir: str, screenshot_name: str = "游戏截图.png") -> None:
    """离线诊断模式：在参考截图上测试全部区域识别与置信度，并输出标注预览图"""
    img_path = os.path.join(base_dir, screenshot_name)
    frame = imread_unicode(img_path)
    matcher = ImageMatcher(base_dir)
    vis = frame.copy()

    fh, fw = frame.shape[:2]
    # 绘制各搜索 ROI 区域边界（浅灰虚线框替代为细实线便于观测）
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

    print("=== 离线图像识别自检结果 ===")
    print(f"1. 牌库诗怀雅: found={card.found}, score={card.score:.4f}, center=({card.center_x}, {card.center_y})")
    print(f"2. 刷新按钮  : found={refresh.found}, score={refresh.score:.4f}, center=({refresh.center_x}, {refresh.center_y})")
    print(f"3. 备战诗怀雅: found={bench.found}, score={bench.score:.4f}, center=({bench.center_x}, {bench.center_y})")
    print(f"4. 装备栏金币: count={len(coins)}, details={[(round(c.score, 4), (c.center_x, c.center_y)) for c in coins]}")
    print(f"5. 出售按钮  : found={sell.found}, score={sell.score:.4f}, center=({sell.center_x}, {sell.center_y})")

    for label, res, col in [
        ("Refresh", refresh, (0, 255, 255)),
        ("Shihuaiya", bench, (255, 0, 255)),
    ]:
        if res.found:
            x, y, w, h = res.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), col, 2)
            cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)

    for idx, c in enumerate(coins, 1):
        x, y, w, h = c.box
        cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
        cv2.circle(vis, (c.center_x, c.center_y), 3, (0, 0, 255), -1)

    out_path = os.path.join(base_dir, "debug_preview.png")
    ok, buf = cv2.imencode(".png", vis)
    if ok:
        buf.tofile(out_path)
        print(f"\n[完成] 已生成标注结果图: {out_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="明日方舟卫戍协议诗怀雅刷金币自动脚本")
    parser.add_argument("--cycles", type=int, default=TARGET_CYCLES, help="运行轮数，默认 3")
    parser.add_argument("--test", action="store_true", help="使用游戏截图.png运行离线识别检测")
    args = parser.parse_args()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    if args.test:
        run_offline_self_test(script_dir)
    else:
        run_automation(script_dir, args.cycles)
