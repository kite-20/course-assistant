"""Run PDF inspection in a child process so malformed files have a time limit."""

import json
import sys

from pypdf import PdfReader


def inspect_pdf(path):
    try:
        reader = PdfReader(path, strict=True)
        if reader.is_encrypted:
            return {"ok": False, "error": "此 PDF 已加密，请先解除密码保护再上传。"}
        count = len(reader.pages)
        if not count:
            return {"ok": False, "error": "此 PDF 没有页面，请选择包含内容的 PDF。"}
        if count > 1000:
            return {"ok": False, "error": "此 PDF 超过 1000 页，请拆分后上传。"}
        for page in reader.pages:
            width, height = float(page.mediabox.width), float(page.mediabox.height)
            if not 0 < width <= 20000 or not 0 < height <= 20000:
                return {"ok": False, "error": "此 PDF 的页面尺寸异常，请重新导出文件。"}
        return {"ok": True, "page_count": count}
    except Exception:
        return {"ok": False, "error": "无法读取此 PDF，文件可能已损坏，请重新导出后上传。"}


if __name__ == "__main__":
    print(json.dumps(inspect_pdf(sys.argv[1]), ensure_ascii=True))

