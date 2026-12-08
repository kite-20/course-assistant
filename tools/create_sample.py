"""Create the bundled, explicitly labeled sample course document."""

from pathlib import Path

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parent.parent


def create_sample():
    target = ROOT / "assets" / "操作系统导学（示例）.pdf"
    target.parent.mkdir(parents=True, exist_ok=True)
    pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))
    page_width, page_height = A4
    pdf = canvas.Canvas(str(target), pagesize=A4)
    pdf.setTitle("操作系统导学（示例）")
    pdf.setAuthor("知页示例资料")

    def text(value, x, y, size=11, color="#4c554e"):
        pdf.setFont("STSong-Light", size)
        pdf.setFillColor(HexColor(color))
        pdf.drawString(x, y, value)

    def frame(page, chapter, title, subtitle):
        pdf.setFillColor(HexColor("#176b50"))
        pdf.rect(0, page_height - 12, page_width, 12, fill=1, stroke=0)
        text("知页  /  课程示例资料", 48, page_height - 49, 10, "#7e8c7d")
        text(chapter, 48, page_height - 108, 10, "#176b50")
        text(title, 48, page_height - 151, 28, "#243d2d")
        text(subtitle, 48, page_height - 182, 11, "#89917e")
        pdf.setStrokeColor(HexColor("#dfe5d9"))
        pdf.line(48, page_height - 208, page_width - 48, page_height - 208)
        pdf.line(48, 60, page_width - 48, 60)
        text("示例资料 · 用于文件上传与预览体验", 48, 39, 9, "#9aa18e")
        text(f"{page:02}", page_width - 64, 39, 10, "#82967a")

    def section(y, number, heading, lines):
        text(number, 48, y, 10, "#91a185")
        text(heading, 76, y, 15, "#35533c")
        for index, line in enumerate(lines):
            text(line, 76, y - 30 - index * 23)

    frame(1, "第一章  /  导学", "操作系统", "从资源管理出发，理解程序与计算机之间的协作。")
    section(576, "01", "操作系统做什么？", [
        "操作系统管理处理器、内存、文件和输入输出设备，",
        "为应用程序提供执行环境与公共服务。",
        "本资料用于演示，不对应任何指定课程的完整教学内容。",
    ])
    section(439, "02", "三个观察角度", [
        "资源管理：让多个任务协调使用有限的计算机资源。",
        "抽象接口：通过进程、文件等抽象组织复杂的硬件能力。",
        "运行保护：限制程序之间不恰当的访问与干扰。",
    ])
    section(302, "03", "本资料包含", [
        "第 1 页：操作系统概览",
        "第 2 页：进程与线程",
        "第 3 页：死锁的必要条件",
    ])
    pdf.showPage()

    frame(2, "第二章  /  执行与调度", "进程与线程", "两个常见概念，以及它们在资源与执行上的不同侧重。")
    section(576, "01", "进程", [
        "进程通常是操作系统分配和管理资源的基本单位。",
        "不同进程拥有各自的地址空间等运行资源。",
        "进程之间可以通过明确的进程间通信机制交换数据。",
    ])
    section(439, "02", "线程", [
        "线程是进程中的执行单元。",
        "同一进程内的线程共享进程的部分资源，",
        "同时保留各自的执行状态，例如寄存器状态和栈。",
    ])
    section(302, "03", "思考题", [
        "为什么同一进程内的线程共享数据时需要同步？",
        "提示：多个执行流可能同时读写同一份可变数据。",
    ])
    pdf.showPage()

    frame(3, "第三章  /  并发与资源", "理解死锁", "从资源占用与等待关系，观察一组任务为什么无法推进。")
    section(576, "01", "四个必要条件", [
        "互斥：某些资源一次只能由一个任务使用。",
        "占有并等待：持有资源的任务继续等待其他资源。",
        "不可剥夺：资源不能被其他任务强行取走。",
        "循环等待：任务之间形成循环的资源等待关系。",
    ])
    section(416, "02", "判断时注意", [
        "这些是经典资源模型下产生死锁的必要条件。",
        "仅列出条件，不等于证明某个具体系统已经死锁。",
        "实际判断还需检查任务的资源分配和请求关系。",
    ])
    section(279, "03", "复习任务", [
        "画出两个任务、两个资源形成循环等待的例子。",
        "尝试说明统一资源申请顺序如何破坏循环等待。",
    ])
    pdf.save()
    print(target)


if __name__ == "__main__":
    create_sample()

