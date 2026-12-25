"""采集向导只在 GUI 线程切换步骤，USB、制卡和目录监看统一交给窗口的单个 Worker。"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from . import camera, chart
from .batch import IncompleteBatch, InvalidChart
from .models import BODIES, XT50, ModelMismatch, lacks_reala
from .workflow import Job, TARGET, is_builtin


CONNECT = ("在机身「网络/USB 设置」中完成两项设置。\n"
           "1. 将「USB供电/设置」选为「自动」或「电源关闭/通信开启」。\n"
           "2. 将「连接模式」选为「USB RAW转换/备份恢复」。\n"
           "退出 X RAW STUDIO、照片和图像捕捉，用数据线直连一台相机，再开机。")
AUTOMATIC = "自动切换胶片、校验并按选项入库。只清理本次已校验保存的临时 JPEG。"
STAGES = ("连接机身", "检查色卡", "采集胶片", "查看结果")


class Guide:
    def __init__(self, panel, timer):
        self.panel = panel
        self.timer = timer
        timer.setSingleShot(True)
        timer.timeout.connect(self._detect)
        self.info = {}
        self.manual = self.armed = False
        self.page = None
        self.next_action = self.other_action = None

    def _page(self, number, title, text, button, action, alternative="", other=None, **fields):
        p = self.panel
        # 只有固定的步骤名称使用富文本。路径、固件和错误信息均以纯文本显示。
        if number != self.page or action:
            p.scroll.verticalScrollBar().setValue(0)
        self.page = number
        labels = [f"{i}&nbsp;{label}" for i, label in enumerate(STAGES, 1)]
        labels[number - 1] = f"<b>【{labels[number - 1]}】</b>"
        p.steps.setText(" › ".join(labels))
        p.headline.setText(title)
        p.hint.setText(text)
        p.start.setText(button)
        p.start.setEnabled(action is not None)
        self.next_action, self.other_action = action, other
        p.alternate.setText(alternative)
        p.alternate.setVisible(other is not None)
        p.alternate.setEnabled(other is not None)
        p._fields(**fields)

    def primary(self):
        if self.next_action:
            self.next_action()

    def secondary(self):
        if self.other_action:
            self.other_action()

    def leave(self):
        self.timer.stop()
        self.armed = False
        self.next_action = self.other_action = None
        self.panel.stop.setEnabled(False)

    def enter(self):
        self.leave()
        p = self.panel
        self.info = {}
        self.manual = False
        self.reconnects = 0
        self.bound = None
        self.summary = ""
        p.model.hide()
        p.detected.show()
        p.detected.setText("自动识别机型")
        p.reveal.setEnabled(False)
        p.progress.setValue(0)
        p.log.clear()
        self._connection()
        if p.isVisible():
            self.timer.start(250)

    def _connection(self):
        p = self.panel
        heading = "连接 " + "、".join(BODIES)
        if self.bound:
            heading = f"请重新连接 {self.bound}，已完成的模式会保留"
        text = CONNECT + ("\n连接成功后将自动继续。" if self.armed else
                          "\n请备足电量和磁盘空间。仅 X-T5 采集 REALA ACE 需要 4.00 或以上固件。"
                          "\n打开向导只检测连接。点击开始后" + AUTOMATIC)
        self._page(1, heading, text, "等待连接…" if self.armed else "开始采集",
                   None if self.armed else self._arm, "使用手动显影向导", self._manual)
        p.status.setText("等待机身 · 正在自动检测")
        p.stop.setEnabled(self.armed)
        p.action.setEnabled(not self.armed and p.worker is None)
        p.alternate.setEnabled(p.worker is None)

    def _detect(self):
        p = self.panel
        if p.guided and p.isVisible() and not p.closing and not self.manual:
            # 用户正在挑选高级任务时，后台检测不能收起下拉菜单。
            if p.action.view().isVisible():
                self.timer.start(1000)
                return
            p._submit(Job("probe"), quiet=True)

    def _arm(self):
        self.timer.stop()
        self.armed = True
        self._connection()
        if self.panel.worker is None:
            self.panel._submit(Job("probe"))

    def _identified(self, info):
        p = self.panel
        model = info["model"]
        if self.bound and self.bound != model:
            self._connection_error(f"本轮使用 {self.bound}，当前连接了 {model}。请接回原机型再继续。",
                                   changed=True)
            return
        self.info = info
        p.model.setCurrentText(model)
        p.detected.setText(f"{model}  ·  固件 {info['firmware'] or '未知'}")
        p.progress.setValue(0)
        p.log.appendPlainText(f"已识别 {p.detected.text()}，USB RAW 可用。")
        p.status.setText("连接成功")
        self._card_location()
        if self.armed:
            self._begin()
        elif not p.raf.text():
            self._card("没有找到这台机型的色卡。")
        else:
            tip = (self._firmware_tip() or "优先采集 REALA ACE。") + AUTOMATIC
            self._page(2, f"{model} 已连接，准备校验色卡", tip, "开始采集", self._begin,
                       "使用手动显影向导", self._manual, raf=True, output=True, resume=True, install=True)

    def _firmware_tip(self):
        if lacks_reala(self.info):
            return "当前固件低于 4.00，自动跳过 REALA ACE，继续采集其余 19 种。\n"
        return ""

    def _connection_error(self, reason, *, changed=False):
        p = self.panel
        self.armed = False
        p.stop.setEnabled(False)
        p.action.setEnabled(True)
        p.status.setText("等待检查连接")
        self._page(1, "检查 USB 连接", reason if changed else reason + "\n" + CONNECT,
                   "重试并继续", self._arm, "重新识别机型" if changed else "使用手动显影向导",
                   self.enter if changed else self._manual)

    def _card_location(self):
        p = self.panel
        if p.raf.text().strip():
            p.folder = Path(p.raf.text().strip()).expanduser().parent
            p.reveal.setText("打开色卡目录")
            p.reveal.setEnabled(True)
        else:
            p.reveal.setEnabled(False)

    def _card(self, reason):
        p = self.panel
        self.armed = False
        p.section.set_expanded(True)
        p.status.setText("需要一张匹配的 RAF")
        tip = (reason + "\n请选择带 capture.json 的 SBT00001.RAF，或这台相机的"
               f"{BODIES[p._model].template_hint}。向导会在副本中制作色卡，然后自动继续。")
        if p._model == XT50.name:
            tip += ("\n没有镜头时，可在「按钮/拨盘设置」中开启「无镜头拍摄」，"
                    "盖好机身盖，选日光白平衡拍一张，再将 RAF 复制到电脑。")
        self._page(2, f"选择 {p._model} 色卡或未压缩原片", tip,
                   "使用此 RAF 继续", self._begin, "重新检测机身", self.enter,
                   raf=True, jpeg_folder=self.manual, output=True, install=True, resume=True)

    def model_changed(self):
        if self.manual:
            self._manual()

    def _manual(self):
        self.leave()
        self.manual = True
        p = self.panel
        self.bound = None
        p.action.setEnabled(True)
        p.model.show()
        p.detected.hide()
        p.section.set_expanded(True)
        self._card_location()
        builtin = bool(p.raf.text()) and is_builtin(Path(p.raf.text()))
        if not p.jpeg_folder.text() and p.raf.text() and not builtin:
            p.jpeg_folder.setText(str(Path(p.raf.text()).parent))
        p.status.setText("手动显影 · 已停止 USB 检测")
        tip = ("开始后会将内置色卡复制到任务目录，显影目录留空时自动使用副本所在目录。"
               if builtin else "没有色卡时也可选同机型未压缩 RAF。")
        self._page(2, "选择机型和 JPEG 保存目录",
                   tip + "用 X RAW STUDIO 打开色卡 RAF。向导会提示要切换的胶片，自动读取保存到指定目录的"
                   "全尺寸 JPEG。每种模式只保留一份。",
                   "开始引导", self._begin, "返回自动采集", self.enter,
                   raf=True, jpeg_folder=True, output=True, install=True, resume=True)

    def _begin(self):
        p = self.panel
        self.timer.stop()
        self.armed = False
        p.stop.setEnabled(False)
        p.action.setEnabled(True)
        self.summary = ""
        self.partial = False
        self.completed = self.skipped = self.failed = 0
        self.bound = p._model
        job = p._job("watch" if self.manual else "batch")
        if not job.source:
            self._card("请先选择文件。")
            return
        p.progress.setValue(0)
        if job.source.name != TARGET:
            self._page(2, "正在制作色卡", "原始照片保持不变。制卡后自动继续。", "制卡中…", None)
            p.status.setText("校准感光数据")
            p._submit(replace(job, action="prepare"))
            return
        if self.manual and job.jpeg is None and not is_builtin(job.source):
            job = replace(job, jpeg=job.source.parent)
            p.jpeg_folder.setText(str(job.jpeg))
        if self.info.get("model") == job.model:
            job = replace(job, firmware=self.info["firmware"])
        self._page(2, "正在检查色卡与上次结果", "核对机型和文件内容，检查已完成的模式。", "采集中…", None)
        p.status.setText("准备采集")
        p._submit(job)

    def update(self, step):
        p = self.panel
        if p.closing or p.worker is None or p.worker.cancelled:
            return
        if step.status == "summary":
            self.summary = step.message
            return
        if step.status == "chart":
            p.raf.setText(step.message)
            if not p.jpeg_folder.text() or is_builtin(Path(p.jpeg_folder.text())):
                p.jpeg_folder.setText(str(Path(step.message).parent))
            self._card_location()
            return
        if step.status == "upload":
            p.status.setText("色卡校验通过")
            self._page(2, "正在向机身发送色卡", step.message, "发送中…", None)
            return
        index = list(chart.FILMS).index(step.film) + 1
        title = f"{index:02d} / {len(chart.FILMS)}    {step.film}"
        self.completed += step.status in ("ok", "reused")
        self.skipped += step.status == "skipped"
        self.failed += step.status == "failed"
        p.status.setText(f"已完成 {self.completed}/{len(chart.FILMS)}　跳过 {self.skipped}　待补采 {self.failed}")
        if step.status == "waiting":
            body = BODIES[p._model]
            self._card_location()
            text = (f"在 X RAW STUDIO 用色卡 {TARGET} 切到 {step.film}，导出 JPEG 精细，"
                    f"L {body.ratio}（{body.width} × {body.height}）、sRGB、DR100、原片白平衡，保留 EXIF。"
                    "曝光、白平衡偏移、高光、阴影、色彩、黑白色调、清晰度、锐度和降噪归零。"
                    "关闭颗粒、色彩增强、蓝色增强、柔肤、镜头优化和动态范围优先。\n"
                    f"保存到 {p.jpeg_folder.text()}\n{step.message}")
            self._page(3, f"{index:02d}/{len(chart.FILMS)}　请切到 {step.film}", text, "等待 JPEG…", None,
                       "跳过此模式", step.skip.set)
        else:
            self.partial |= step.status in ("skipped", "failed")
            tip = step.message
            if step.status == "render":
                tip += "。保持连接即可，无需在相机上切换。"
            self._page(3, title, tip, "采集中…", None)

    def pause(self):
        self.leave()
        p = self.panel
        p.action.setEnabled(True)
        p.resume.setChecked(True)
        p.status.setText("已停止 · 已通过的结果保留")
        self._page(1, "采集已停止", "可以继续补采，或重新检测另一台机身。", "继续采集",
                   self._begin if self.manual else self._arm, "重新检测机身", self.enter)

    def finished(self, worker):
        p = self.panel
        error = worker.failure
        action = worker.job.action
        if isinstance(error, camera.Disconnected):
            if action == "batch":
                self.reconnects += 1
                p.resume.setChecked(True)
                p.log.appendPlainText(str(error))
                if self.reconnects > 2:
                    self._connection_error("连接多次中断，请检查电量、数据线和 USB 接口。")
                    return
                self.armed = True
                p.detected.setText(f"{self.bound} 已断开")
            self._connection()
            self.timer.start(1800)
            return
        if error:
            p.log.appendPlainText(worker.error)
            p.resume.setChecked(True)
            if isinstance(error, (InvalidChart, camera.ChartRejected)) or action == "prepare":
                self._card(str(error))
            elif isinstance(error, (camera.CameraError, ModelMismatch)) or action == "probe":
                self._connection_error(str(error), changed=isinstance(error, ModelMismatch))
            elif isinstance(error, IncompleteBatch):
                self._result(worker, str(error))
            else:
                p.status.setText("需要检查文件或保存位置")
                p.section.set_expanded(True)
                self._page(2, "检查设置后继续", str(error), "重试", self._begin,
                           "重新检测机身", self.enter, raf=True, jpeg_folder=self.manual,
                           output=True, install=True, resume=True)
            return
        if action == "probe":
            self._identified(worker.result)
        elif action == "prepare":
            p.raf.setText(str(worker.result))
            self._card_location()
            self._begin()
        else:
            self._result(worker)

    def _result(self, worker, error=""):
        p = self.panel
        if worker.result:
            p._folder(worker.result)
        p.resume.setChecked(True)
        partial = self.partial or bool(error)
        p.status.setText("有跳过或未完成的模式" if partial else "全部完成")
        if error:
            tip = error + " 详情见下方日志。"
        elif worker.job.install:
            tip = ("在 SuperViewer 切换照片，进入「调色 → 外观、PP 与 LUT → 品牌风格 LUT」，"
                   f"查找「本地 · {p._model}」。")
        else:
            tip = "已保存 .cube 文件。可在 SuperViewer 的品牌风格 LUT 中导入。"
        if not self.manual:
            tip += " USB 会话已结束，可以断开机身。"
        if partial:
            self._page(4, self.summary or p.status.text(), tip, "补采缺项", self._begin,
                       "返回自动采集" if self.manual else "使用手动显影向导",
                       self.enter if self.manual else self._manual)
        else:
            self._page(4, self.summary or p.status.text(), tip, "完成", p.close)
