"""图片导出的有界任务调度。进度、结果交接和线程池关闭都由调用线程负责。"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, wait

from app_common.file_browser._work_pool import BrowserWorkPool


def run_export_tasks(items, process, *, workers, check_cancel, completed,
                     ordered=False, discard=lambda result: None):
    """最多保留 workers 个任务（含已完成但待交接的结果）。

    ordered 用于必须按列表顺序发布的成片。completed 接管结果，包括回调异常时的清理。
    """
    iterator = iter(items)
    pending = {}
    pool = BrowserWorkPool(workers)
    try:
        pool.set_thumbnail_mode(False)
        while True:
            check_cancel()
            while len(pending) < workers:
                try:
                    item = next(iterator)
                except StopIteration:
                    break
                pending[pool.submit(process, item)] = item
            if not pending:
                break
            if ordered:
                ready = (next(iter(pending)),)
            else:
                ready, _ = wait(pending, return_when=FIRST_COMPLETED)
            for future in ready:
                result = future.result()
                check_cancel()
                completed(pending.pop(future), result)
    finally:
        # 等待正在读图、写临时文件的线程安全返回，再释放未交接的资源。
        pool.shutdown()
        for future in pending:
            if not future.cancelled() and future.exception() is None:
                discard(future.result())
