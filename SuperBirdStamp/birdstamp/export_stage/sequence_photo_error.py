"""保留去抖动失败照片的身份，GUI 不从本地化错误文字猜测文件名。"""
from contextlib import contextmanager
from pathlib import Path

from .video_export_cancelled_error import VideoExportCancelledError


# 供预览与修复入口共同判断，不能靠解析错误文案来决定是否接力。
MATCH_STAGE = '匹配参考区'
BRIDGE_STAGE = '衔接接力选区'
OVERLAP_STAGE = '求共同画幅'


class SequencePhotoError(ValueError):
    def __init__(self, source_path, message, *, reference_path=None, failed_path=None, stage=''):
        self.source_path = Path(source_path)
        # source_path marks the end of the valid prefix; a bridge can fail on a different photo.
        self.failed_path = Path(failed_path) if failed_path is not None else self.source_path
        self.reference_path = Path(reference_path) if reference_path is not None else None
        self.stage = stage
        self.message = str(message)
        super().__init__(f'{self.source_path.name}：{self.message}')


@contextmanager
def sequence_photo_errors(path, *, reference_path=None, stage=''):
    try:
        yield
    except (SequencePhotoError, VideoExportCancelledError):
        raise
    except Exception as exc:
        raise SequencePhotoError(path, str(exc), reference_path=reference_path, stage=stage) from exc
