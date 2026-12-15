"""Small two-card Amex activity export for local accounting checks."""
def workbook():
    from io import BytesIO
    from openpyxl import Workbook
    book=Workbook()
    tab=book.active
    tab.title='Transaction Details'
    tab.append(['Prepared for','Example'])
    tab.append(['Date','Description','Card Member','Account #','Amount','Appears On Your Statement As','Reference','Category'])
    tab.append(['12/02/2026','Ad purchase','A Example','-12345',80,'Ad purchase','TX1','Business Services-Advertising Services'])
    tab.append(['12/03/2026','Autopay payment - thank you','A Example','-12345',-70,'Payment','TX2',''])
    tab.append(['12/04/2026','Shop','B Example','-45678',5,'Shop','TX3','Retail'])
    tab=book.create_sheet('Transaction Summary')
    tab.append(['Card Member','Payments & Credits','Charges','Total'])
    tab.append(['Total',-70,85,15])
    out=BytesIO();book.save(out);return out.getvalue()
