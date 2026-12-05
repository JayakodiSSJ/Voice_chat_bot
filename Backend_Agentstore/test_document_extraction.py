import io
import zipfile

import ingestion_service as ing

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"'


def make_zip(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, content in files.items():
            z.writestr(name, content)
    return buffer.getvalue()


def test_docx_joins_split_runs_so_words_stay_whole():
    xml = (
        f'<w:document {W}><w:body>'
        "<w:p><w:r><w:t>මහ</w:t></w:r><w:r><w:t>න්සියි</w:t></w:r><w:r><w:t xml:space=\"preserve\"> අද</w:t></w:r></w:p>"
        "<w:p><w:r><w:t>Annual </w:t></w:r><w:r><w:t>leave</w:t></w:r><w:r><w:tab/></w:r><w:r><w:t>14 days</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    text = ing._extract_docx_text(make_zip({"word/document.xml": xml, "word/styles.xml": f"<w:styles {W}/>"}))
    assert "මහන්සියි අද" in text
    assert "Annual leave 14 days" in text


def test_docx_includes_table_cells_and_headers_but_not_theme_noise():
    doc = (
        f"<w:document {W}><w:body><w:tbl><w:tr><w:tc><w:p><w:r><w:t>Plan</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>Rs. 1500</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:body></w:document>"
    )
    header = f"<w:hdr {W}><w:p><w:r><w:t>Company Handbook</w:t></w:r></w:p></w:hdr>"
    theme = "<a:theme><a:t>Calibri Light</a:t></a:theme>"
    text = ing._extract_docx_text(make_zip({"word/document.xml": doc, "word/header1.xml": header, "word/theme/theme1.xml": theme}))
    assert "Plan Rs. 1500" in text and "Company Handbook" in text
    assert "Calibri" not in text


def test_pptx_reads_slides_in_order_with_notes():
    def slide(*lines):
        paras = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in lines)
        return f"<p:sld {A}><p:cSld><p:spTree>{paras}</p:spTree></p:cSld></p:sld>"

    files = {
        "ppt/slides/slide2.xml": slide("Second slide"),
        "ppt/slides/slide10.xml": slide("Tenth slide"),
        "ppt/slides/slide1.xml": slide("Title", "Subtitle"),
        "ppt/notesSlides/notesSlide1.xml": slide("Say hello first"),
    }
    text = ing._extract_pptx_text(make_zip(files))
    assert text == "Title Subtitle Say hello first Second slide Tenth slide"


def test_extract_file_text_routes_pptx():
    xml = f'<p:sld {A}><a:p><a:r><a:t>Hi there</a:t></a:r></a:p></p:sld>'
    raw = make_zip({"ppt/slides/slide1.xml": xml})
    assert ing.IngestionService._extract_file_text(object.__new__(ing.IngestionService), "deck.pptx", raw) == "Hi there"
