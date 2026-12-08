"""Build small deterministic text/image/blank PDF inputs without external services."""

import io

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject


def make_pdf(pages):
    writer = PdfWriter()
    for value in pages:
        page = writer.add_blank_page(width=595, height=842)
        if value is None:
            continue
        stream = DecodedStreamObject()
        if value == "__IMAGE_ONLY__":
            image = DecodedStreamObject()
            image.set_data(bytes([50, 120, 80]) * 100)
            image.update({
                NameObject("/Type"): NameObject("/XObject"),
                NameObject("/Subtype"): NameObject("/Image"),
                NameObject("/Width"): NumberObject(10),
                NameObject("/Height"): NumberObject(10),
                NameObject("/ColorSpace"): NameObject("/DeviceRGB"),
                NameObject("/BitsPerComponent"): NumberObject(8),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({
                    NameObject("/Scan"): writer._add_object(image),
                }),
            })
            stream.set_data(b"q 300 0 0 300 100 400 cm /Scan Do Q")
        else:
            font = DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"): DictionaryObject({
                    NameObject("/F1"): writer._add_object(font),
                }),
            })
            escaped = value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            stream.set_data(f"BT /F1 16 Tf 50 750 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()

