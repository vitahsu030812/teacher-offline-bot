"""
第 3 步的兩條規則（在 AI 之前先跑，AI 出錯也不會漏掉緊急訊息）：
1. 緊急關鍵字：訊息裡出現任何一個 → 緊急
2. 連續轟炸：同一位家長在 N 分鐘內傳了 M 則以上 → 越界（對應教育部指引「密集傳訊息」的樣態）
"""
import threading
from collections import defaultdict, deque
from datetime import timedelta


def find_emergency_keyword(text, keywords):
    """回傳第一個命中的關鍵字；沒有命中回傳 None。"""
    for kw in keywords:
        if kw and kw in text:
            return kw
    return None


class BurstCounter:
    """記錄每位家長最近的傳訊時間（只放記憶體，重開程式就歸零，這樣就夠了）。"""

    def __init__(self):
        self._times = defaultdict(deque)
        self._lock = threading.Lock()

    def add(self, user_id, when, minutes):
        """記下這一則，回傳這位家長在最近 minutes 分鐘內一共傳了幾則（含這一則）。"""
        window = timedelta(minutes=minutes)
        with self._lock:
            q = self._times[user_id]
            q.append(when)
            while q and when - q[0] > window:
                q.popleft()
            return len(q)


class Cooldown:
    """同一位家長的緊急通知，5 分鐘內只推播一次給老師，避免洗版、也省每月 200 則額度。"""

    def __init__(self, minutes=5):
        self._last = {}
        self._window = timedelta(minutes=minutes)
        self._lock = threading.Lock()

    def ready(self, user_id, when):
        with self._lock:
            last = self._last.get(user_id)
            if last and when - last < self._window:
                return False
            self._last[user_id] = when
            return True
