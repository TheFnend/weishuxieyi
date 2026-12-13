"""
明日方舟·卫戍协议 自动刷商店脚本（摆渡人 / 拜松 / 灰喉）

流程：反复刷新商店 -> 只要出现目标干员任意一个就双击购买 -> 在备战席定位后单击 -> 点击出售，
随后继续刷新，循环往复。终端实时统计每个干员的购买次数，按 F12 可随时急停。

本脚本参照 auto_shihuaiya.py 的窗口定位 / 截图 / 热键框架编写，为独立脚本，不影响原脚本。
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
# 目标干员列表：(中文名, 模板前缀)。整卡模板为 "<前缀>.png"，备战席小人为 "<前缀>1.png"
OPERATORS: List[Tuple[str, str]] = [
    ("摆渡人", "baiduren"),
    ("拜松", "baisong"),
    ("灰喉", "huihou"),
]

# 基准参考尺寸（与原始脚本保持一致）
REF_WINDOW_SIZE = (833, 491)

# 模板匹配阈值（0~1，越高越严格）
THRESH_CARD = 0.60        # 整卡定位门槛（宽松，只用于“找到位置”）
THRESH_CARD_HIGH = 0.90   # 整卡极高置信度直通阈值
THRESH_CARD_NAME = 0.72   # 干员名文字区校验阈值（主判据，非对角<=0.49，安全）
THRESH_CARD_FACE = 0.68   # 卡牌立绘核心区分值（仅用于日志参考）
THRESH_BENCH = 0.60       # 备战席小人阈值（非对角<=0.37，安全）
THRESH_REFRESH = 0.70     # 刷新按钮阈值
THRESH_SELL = 0.72        # 出售按钮阈值

# 卡牌子区域裁剪比例（自动检测失败时的兜底值）：(x0, y0, x1, y1)，基于整卡尺寸
CARD_NAME_RATIO = (0.20, 0.82, 0.80, 0.97)   # 兜底：底部名字文字区
CARD_FACE_RATIO = (0.45, 0.08, 0.99, 0.60)   # 立绘/脸部核心区（仅日志参考）

# 归一化搜索区域 ROI：(x_min, y_min, x_max, y_max)，均相对于游戏窗口宽高
ROI_SHOP = (0.03, 0.58, 0.96, 1.00)      # 底部商店牌库区域
ROI_REFRESH = (0.74, 0.52, 1.00, 0.82)   # 右下角刷新按钮区域
ROI_BENCH = (0.04, 0.48, 0.90, 0.82)     # 备战席区域（放置待售干员）
ROI_FULL = (0.00, 0.00, 1.00, 1.00)      # 全窗口区域（出售按钮弹出位置不固定）

# 多倍率候选（整卡/备战席小人按“截图原生尺度”匹配，仅做小幅微调防漏识别，避免乱配误判）
SCALES_CARD = (1.0, 1.06, 0.94)     # 整卡（用户截图原生尺度附近）
SCALES_BENCH = (1.0, 1.06, 0.94)    # 备战席小人（用户截图原生尺度附近）
SCALES_UI = (1.0, 2.0, 1.5, 1.25, 0.8, 1.75, 0.5)  # 刷新 / 出售按钮等仓库内置 UI 模板（需兼容窗口缩放）

# 动作延迟参数（秒）
DELAY_BEFORE_START = 3.0
DELAY_AFTER_REFRESH = 0.40
DELAY_DOUBLE_CLICK = 0.09
DELAY_AFTER_BUY = 0.60        # 购买后等待干员落位备战席
DELAY_AFTER_CLICK_CHAR = 0.35  # 单击备战席干员后等待出售按钮弹出
DELAY_AFTER_SELL = 0.45        # 点击出售后等待结算

# 单次寻卡最大连续刷新次数，防止异常空点
MAX_REFRESH_PER_CARD = 200
# 购买后等待备战席出现干员的最长轮询次数
BENCH_POLL_TIMES = 15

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


def detect_name_ratio(card: np.ndarray) -> Optional[Tuple[float, float, float, float]]:
    """
    自动检测卡牌底部“干员名文字”的紧凑包围盒（白字），返回归一化 (x0, y0, x1, y1)。
    干员名是整卡中辨识度最高的部分；裁到纯文字可大幅提升区分度（避免相同的名牌底/职业图标干扰）。
    检测失败时返回 None（调用方回退到固定比例）。
    """
    h, w = card.shape[:2]
    y0, y1 = int(h * 0.82), int(h * 0.97)
    x0, x1 = int(w * 0.20), int(w * 0.80)
    sub = card[y0:y1, x0:x1]
    if sub.size == 0:
        return None
    gray = cv2.cvtColor(sub, cv2.COLOR_BGR2GRAY)
    mask = (gray > 185).astype(np.uint8)  # 干员名为亮白字
    xs = np.where(mask.sum(axis=0) > 1)[0]
    ys = np.where(mask.sum(axis=1) > 1)[0]
    if len(xs) == 0 or len(ys) == 0:
        return None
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


def find_emulator_window() -> Tuple[int, Tuple[int, int, int, int]]:
    """查找 MuMu 模拟器 / 明日方舟窗口，返回 (hwnd, (left, top, width, height))"""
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
        print(f"[提示] 枚举系统窗口受限（{exc}）。")

    if not candidates:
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
    """图像识别引擎：加载模板、多倍率匹配、ROI 裁剪"""

    def __init__(self, base_dir: str) -> None:
        self.base_dir = base_dir
        self._cache: Dict[Tuple[str, float], np.ndarray] = {}
        self._tpls: Dict[str, np.ndarray] = {}

        for _cn, stem in OPERATORS:
            card = imread_unicode(os.path.join(base_dir, f"{stem}.png"))
            self._tpls[f"card:{stem}"] = card
            self._tpls[f"bench:{stem}"] = imread_unicode(os.path.join(base_dir, f"{stem}1.png"))

            # 干员名文字区（主判据）：优先自动检测紧凑文字包围盒，失败则回退固定比例
            ch, cw = card.shape[:2]
            name_ratio = detect_name_ratio(card) or CARD_NAME_RATIO
            nx0, ny0, nx1, ny1 = name_ratio
            self._tpls[f"card_name:{stem}"] = card[
                int(ch * ny0):max(int(ch * ny0) + 4, int(ch * ny1)),
                int(cw * nx0):max(int(cw * nx0) + 4, int(cw * nx1)),
            ]
            # 立绘核心区（仅日志参考）
            fx0, fy0, fx1, fy1 = CARD_FACE_RATIO
            self._tpls[f"card_face:{stem}"] = card[
                int(ch * fy0):max(int(ch * fy0) + 4, int(ch * fy1)),
                int(cw * fx0):max(int(cw * fx0) + 4, int(cw * fx1)),
            ]
        self._tpls["ui:refresh"] = imread_unicode(os.path.join(base_dir, "shuaxin.png"))
        self._tpls["ui:sell"] = imread_unicode(os.path.join(base_dir, "chushou.png"))

        self.last_shop_debug = ""

    def get_tpl(self, key: str, scale: float) -> np.ndarray:
        """按缩放倍率获取模板（带缓存）"""
        s = round(scale, 3)
        if abs(s - 1.0) < 0.015:
            return self._tpls[key]
        ck = (key, s)
        if ck not in self._cache:
            base = self._tpls[key]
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

    def _match_multiscale(
        self,
        frame: np.ndarray,
        key: str,
        roi: Tuple[float, float, float, float],
        threshold: float,
        scales: Tuple[float, ...],
    ) -> MatchResult:
        """在 ROI 内对同一模板尝试多个缩放倍率，返回最佳命中"""
        roi_img, ox, oy = self._crop_roi(frame, roi)
        best = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        for s in scales:
            tpl = self.get_tpl(key, s)
            th, tw = tpl.shape[:2]
            if roi_img.shape[0] < th or roi_img.shape[1] < tw:
                continue
            res = cv2.matchTemplate(roi_img, tpl, cv2.TM_CCOEFF_NORMED)
            _, max_val, _, max_loc = cv2.minMaxLoc(res)
            if max_val > best.score:
                x = ox + int(max_loc[0])
                y = oy + int(max_loc[1])
                best = MatchResult(
                    bool(max_val >= threshold), float(max_val),
                    x + tw // 2, y + th // 2, (x, y, tw, th), s,
                )
        return best

    def _verify_card(self, frame: np.ndarray, res: MatchResult, stem: str) -> Tuple[float, float]:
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
        for key, out in ((f"card_name:{stem}", "name"), (f"card_face:{stem}", "face")):
            tpl = self.get_tpl(key, s)
            th, tw = tpl.shape[:2]
            if patch.shape[0] >= th and patch.shape[1] >= tw:
                _, mx, _, _ = cv2.minMaxLoc(cv2.matchTemplate(patch, tpl, cv2.TM_CCOEFF_NORMED))
                if out == "name":
                    name_score = float(mx)
                else:
                    face_score = float(mx)
        return name_score, face_score

    def find_shop_operator(self, frame: np.ndarray) -> Tuple[Optional[str], Optional[str], MatchResult]:
        """
        在商店区域匹配三个目标干员：
        先用整卡在原生尺度附近定位，再用“名字区 / 立绘区”二次校验，全部通过才算命中。
        返回 (中文名, 模板前缀, 结果)；未命中时返回 (None, None, 最佳失败结果)。
        """
        best_name: Optional[str] = None
        best_stem: Optional[str] = None
        best_res = MatchResult(False, 0.0, 0, 0, (0, 0, 0, 0))
        debug_parts: List[str] = []

        for cn, stem in OPERATORS:
            res = self._match_multiscale(frame, f"card:{stem}", ROI_SHOP, THRESH_CARD, SCALES_CARD)
            name_score = 0.0
            face_score = 0.0
            passed = False
            if res.found:
                name_score, face_score = self._verify_card(frame, res, stem)
                # 整卡定位达标，且（整卡极高分直通 或 干员名文字区严格达标）
                # 干员名是唯一文字，非对角<=0.49，是拦截“拜松/灰喉”等相似卡误判的主判据
                if res.score >= THRESH_CARD_HIGH or name_score >= THRESH_CARD_NAME:
                    passed = True
            debug_parts.append(
                f"{cn}={res.score:.3f}@{res.scale:.2f}(名{name_score:.2f}/绘{face_score:.2f}{'/命中' if passed else '/否'})"
            )
            if passed and res.score > best_res.score:
                best_name, best_stem, best_res = cn, stem, res

        self.last_shop_debug = ", ".join(debug_parts)
        return best_name, best_stem, best_res

    def find_bench_operator(self, frame: np.ndarray, stem: str) -> MatchResult:
        """在备战席区域查找指定干员小人"""
        return self._match_multiscale(frame, f"bench:{stem}", ROI_BENCH, THRESH_BENCH, SCALES_BENCH)

    def find_refresh_button(self, frame: np.ndarray) -> MatchResult:
        return self._match_multiscale(frame, "ui:refresh", ROI_REFRESH, THRESH_REFRESH, SCALES_UI)

    def find_sell_button(self, frame: np.ndarray) -> MatchResult:
        return self._match_multiscale(frame, "ui:sell", ROI_FULL, THRESH_SELL, SCALES_UI)


class GameController:
    """屏幕捕获与模拟器键鼠动作控制器"""

    def __init__(self, win_rect: Tuple[int, int, int, int], monitor: HotkeyMonitor) -> None:
        self.win_left, self.win_top, self.win_width, self.win_height = win_rect
        self.monitor = monitor
        pyautogui.FAILSAFE = True
        pyautogui.PAUSE = 0.02

    def capture_window(self) -> np.ndarray:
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


def run_automation(base_dir: str, cycles: int) -> None:
    """执行主循环：刷新 -> 购买 -> 出售，并统计每个干员的购买次数"""
    enable_dpi_awareness()
    matcher = Matcher(base_dir)
    hwnd, win_rect = find_emulator_window()
    activate_window(hwnd)

    monitor = HotkeyMonitor()
    monitor.start()
    ctrl = GameController(win_rect, monitor)

    counts: Dict[str, int] = {cn: 0 for cn, _ in OPERATORS}
    total_refresh = 0
    round_no = 0
    target = cycles

    print(f"\n[准备] 脚本将在 {DELAY_BEFORE_START:.0f} 秒后开始"
          f"{'，计划购买 ' + str(cycles) + ' 次' if cycles > 0 else '（持续循环，按 F12 停止）'}。")
    print("[提示] 运行期间请勿遮挡模拟器窗口；随时按 F12（或将鼠标甩到屏幕最左上角）可紧急停止！\n")

    def print_stats() -> None:
        print("\n========== 购买统计 ==========")
        for cn, _ in OPERATORS:
            print(f"  {cn}：{counts[cn]} 次")
        print(f"  合计：{sum(counts.values())} 次 | 刷新次数：{total_refresh}")
        print("==============================")

    try:
        monitor.sleep(DELAY_BEFORE_START)

        while target <= 0 or round_no < target:
            round_no += 1
            print(f"---------- 第 {round_no} 次购买 ----------")

            # 阶段 1：持续刷新，直到商店出现任一目标干员
            refresh_count = 0
            miss_refresh_streak = 0
            picked_name: Optional[str] = None
            picked_stem: Optional[str] = None
            card_res: Optional[MatchResult] = None

            while picked_name is None:
                monitor.check()
                frame = ctrl.capture_window()
                name, stem, res = matcher.find_shop_operator(frame)
                if name is not None:
                    picked_name, picked_stem, card_res = name, stem, res
                    break

                if refresh_count >= MAX_REFRESH_PER_CARD:
                    raise RuntimeError(
                        f"已连续刷新 {MAX_REFRESH_PER_CARD} 次仍未出现目标干员，已安全终止。"
                    )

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
                print(f"  [刷新] 未见目标干员（{matcher.last_shop_debug}），点击刷新"
                      f"（第 {refresh_count} 次，按钮分={refresh_btn.score:.3f}）")
                ctrl.click(refresh_btn.center_x, refresh_btn.center_y)
                monitor.sleep(DELAY_AFTER_REFRESH)

            assert picked_stem is not None and card_res is not None
            print(f"  [购买] 发现 {picked_name}！(置信度={card_res.score:.3f}@{card_res.scale:.2f}, "
                  f"坐标=({card_res.center_x}, {card_res.center_y})) -> 双击购买")
            ctrl.double_click(card_res.center_x, card_res.center_y)
            monitor.sleep(DELAY_AFTER_BUY)

            # 阶段 2：在备战席定位刚买下的干员
            bench_res: Optional[MatchResult] = None
            for _ in range(BENCH_POLL_TIMES):
                frame = ctrl.capture_window()
                r = matcher.find_bench_operator(frame, picked_stem)
                if r.found:
                    bench_res = r
                    break
                monitor.sleep(0.2)

            if bench_res is None:
                raise RuntimeError(
                    f"买下 {picked_name} 后未能在备战席识别到（可能费用不足/备战席已满/阈值过严），已安全停止。"
                )

            counts[picked_name] += 1
            print(f"  [备战席] 定位到 {picked_name}！(置信度={bench_res.score:.3f}@{bench_res.scale:.2f}, "
                  f"坐标=({bench_res.center_x}, {bench_res.center_y}))")

            # 阶段 3：单击干员唤出售按钮 -> 点击出售
            sell_btn = matcher.find_sell_button(frame)
            if not sell_btn.found:
                sell_btn = None
                for _ in range(2):
                    print(f"  [出售] 单击备战席 {picked_name} ({bench_res.center_x}, {bench_res.center_y})...")
                    ctrl.click(bench_res.center_x, bench_res.center_y)
                    monitor.sleep(DELAY_AFTER_CLICK_CHAR)
                    for _ in range(6):
                        frame = ctrl.capture_window()
                        r = matcher.find_sell_button(frame)
                        if r.found:
                            sell_btn = r
                            break
                        monitor.sleep(0.15)
                    if sell_btn is not None:
                        break

            if sell_btn is None:
                raise RuntimeError("单击干员后未检测到“出售”按钮（chushou.png），已安全停止。")

            print(f"  [出售] 发现出售按钮（置信度={sell_btn.score:.3f}@{sell_btn.scale:.2f}, "
                  f"坐标=({sell_btn.center_x}, {sell_btn.center_y})）-> 点击出售")
            ctrl.click(sell_btn.center_x, sell_btn.center_y)
            monitor.sleep(DELAY_AFTER_SELL)
            print(f"  [完成] 已购买并出售 {picked_name}（{picked_name} 累计 {counts[picked_name]} 次）\n")

        print("[完成] 计划购买次数已全部完成！")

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
        ("SHOP", ROI_SHOP, (255, 180, 0)),
        ("REFRESH", ROI_REFRESH, (0, 220, 220)),
        ("BENCH", ROI_BENCH, (255, 0, 255)),
    ]:
        x1, y1 = int(fw * roi[0]), int(fh * roi[1])
        x2, y2 = int(fw * roi[2]), int(fh * roi[3])
        cv2.rectangle(vis, (x1, y1), (x2, y2), color, 1)
        cv2.putText(vis, label, (x1 + 4, y1 + 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, color, 1)

    name, stem, card = matcher.find_shop_operator(frame)
    refresh = matcher.find_refresh_button(frame)
    sell = matcher.find_sell_button(frame)

    print(f"=== {title} (画面={fw}x{fh}) ===")
    print(f"1. 商店目标干员: {name} | 详情=[{matcher.last_shop_debug}]")
    if name is not None:
        print(f"   命中框={card.box} 中心=({card.center_x}, {card.center_y}) 分={card.score:.3f}@{card.scale:.2f}")
    print(f"2. 刷新按钮  : found={refresh.found}, score={refresh.score:.3f}@{refresh.scale:.2f}, "
          f"center=({refresh.center_x}, {refresh.center_y})")
    print(f"3. 出售按钮  : found={sell.found}, score={sell.score:.3f}@{sell.scale:.2f}, "
          f"center=({sell.center_x}, {sell.center_y})")
    print("4. 备战席小人检测（仅提示当前画面是否存在）:")
    for cn, stem in OPERATORS:
        r = matcher.find_bench_operator(frame, stem)
        print(f"   {cn}: found={r.found}, score={r.score:.3f}@{r.scale:.2f}")

    for res, col in [(card, (255, 180, 0)), (refresh, (0, 255, 255)), (sell, (0, 128, 255))]:
        if res.found:
            x, y, w, h = res.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), col, 2)
            cv2.circle(vis, (res.center_x, res.center_y), 3, (0, 0, 255), -1)
    for _cn, stem in OPERATORS:
        r = matcher.find_bench_operator(frame, stem)
        if r.found:
            x, y, w, h = r.box
            cv2.rectangle(vis, (x, y), (x + w, y + h), (0, 255, 0), 2)
            cv2.circle(vis, (r.center_x, r.center_y), 3, (0, 0, 255), -1)

    ok, buf = cv2.imencode(".png", vis)
    if ok:
        buf.tofile(out_path)
        print(f"\n[完成] 已生成标注结果图: {out_path}")


def run_offline_self_test(base_dir: str, screenshot_name: str = "游戏截图.png") -> None:
    """离线诊断：在参考截图上测试识别（该截图可能不含目标干员，用于验证脚本可正常运行）"""
    frame = imread_unicode(os.path.join(base_dir, screenshot_name))
    matcher = Matcher(base_dir)
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "debug_preview.png"), "离线图像识别自检结果")


def run_live_diagnostic(base_dir: str) -> None:
    """实机诊断：抓取当前游戏画面分析识别，不点击鼠标，保存 live_debug.png"""
    enable_dpi_awareness()
    matcher = Matcher(base_dir)
    hwnd, win_rect = find_emulator_window()
    activate_window(hwnd)
    time.sleep(0.3)
    pil_img = pyautogui.screenshot(region=win_rect)
    frame = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)
    _diagnose_frame(matcher, frame, os.path.join(base_dir, "live_debug.png"), "实机画面即时诊断结果")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="明日方舟卫戍协议 刷商店买/卖目标干员脚本")
    parser.add_argument("--cycles", type=int, default=0, help="购买次数，0 表示持续循环直到按 F12（默认 0）")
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
