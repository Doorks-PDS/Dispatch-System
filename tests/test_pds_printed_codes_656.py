import pytest
from pypdf import PdfReader
from reportlab.pdfbase.pdfmetrics import stringWidth
from app.services.documents_store import DocumentsStore


@pytest.mark.parametrize('kind', ['invoice','estimate'])
def test_pdf_item_numbers_fit_column_while_full_codes_survive_save(tmp_path, kind):
    store=DocumentsStore(tmp_path)
    codes=['CMRFL45-WWWMMM-987654321','WWWWWWWWW','LCN4040','i'*19]
    lines=[dict(code=c,description='Replacement arm '+str(i),qty=1,rate=20,taxable=True) for i,c in enumerate(codes)]
    saved=store.create_pdf(kind,dict(customer='Fixture Company',items=lines,date='2026-12-03',tax_rate=8))
    assert [i['code'] for i in saved['items']]==codes
    document=PdfReader(store.dir/saved['filename'])
    printed=[]
    def check(text,cm,tm,font,size):
        if tm[4]==46 and text.strip() and text.strip()!='Item':
            printed.append(text.strip())
            assert tm[4]+stringWidth(text.strip(),'Helvetica',size)<=118-8
    text=''.join(page.extract_text(visitor_text=check) for page in document.pages)
    assert all(code.endswith('…') for code in printed[:2])
    assert len(printed)==4 and all(c.startswith(p.rstrip('…')) for c,p in zip(codes,printed))
    assert printed[2:]==codes[2:]
    assert all(line['description'] in text for line in lines)
