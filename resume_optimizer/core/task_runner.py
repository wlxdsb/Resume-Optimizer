# -*- coding: utf-8 -*-
"""
进程内线程池任务执行器 + 超时巡检线程 + 启动恢复。
"""
import logging
import threading
from concurrent.futures import ThreadPoolExecutor

from core import config_manager, db
from core.utils import now_str

logger = logging.getLogger(__name__)


def expire_timed_out():
    """将所有超过 task_timeout 的 processing 任务置为 failed（巡检逻辑，供线程与测试复用）。"""
    task_timeout = int(config_manager.get("llm.task_timeout"))
    from datetime import datetime, timedelta

    cutoff = (datetime.now() - timedelta(seconds=task_timeout)).strftime("%Y-%m-%d %H:%M:%S")
    cur = db.execute(
        "UPDATE analysis SET status='failed', error_msg='分析超时，请重试', finished_at=? "
        "WHERE status='processing' AND started_at IS NOT NULL AND started_at < ? AND is_deleted=0",
        (now_str(), cutoff),
    )
    if cur.rowcount:
        logger.info("超时置失败 count=%s", cur.rowcount)
    return cur.rowcount or 0


class TaskRunner:
    def __init__(self, max_workers, task_func):
        self.max_workers = max_workers
        self.task_func = task_func
        self.executor = None
        self._stop = threading.Event()
        self._inspector = None
        self._started = False

    def start(self):
        if self._started:
            return
        self.executor = ThreadPoolExecutor(max_workers=self.max_workers, thread_name_prefix="analysis")
        self._stop.clear()
        self._inspector = threading.Thread(target=self._inspector_loop, name="analysis-inspector", daemon=True)
        self._inspector.start()
        self._started = True

    def _wrapped(self, analysis_id):
        try:
            self.task_func(analysis_id)
        except Exception:
            logger.exception("任务执行包装捕获未预期异常 id=%s", analysis_id)

    def submit(self, analysis_id):
        if not self._started or self.executor is None:
            return False
        try:
            self.executor.submit(self._wrapped, analysis_id)
            return True
        except RuntimeError:
            return False

    def _inspector_loop(self):
        while not self._stop.wait(5):
            try:
                expire_timed_out()
            except Exception:
                logger.exception("超时巡检异常")

    def shutdown(self):
        self._stop.set()
        if self.executor is not None:
            self.executor.shutdown(wait=False, cancel_futures=True)
        self._started = False


runner = None


def init_runner(max_workers, task_func):
    global runner
    runner = TaskRunner(max_workers, task_func)
    return runner


def submit(analysis_id):
    if runner is None:
        return False
    return runner.submit(analysis_id)


def shutdown():
    global runner
    if runner is not None:
        runner.shutdown()
        runner = None


def recover_stale_tasks():
    now = now_str()
    cur = db.execute(
        "UPDATE analysis SET status='failed', error_msg='服务重启，任务中断，请重试', finished_at=? "
        "WHERE status IN ('pending','processing')",
        (now,),
    )
    count = cur.rowcount or 0
    if count:
        logger.info("启动恢复：将 %s 个未完成任务置为失败", count)
    return count
