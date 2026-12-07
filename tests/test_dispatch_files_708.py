import unittest
from io import BytesIO
from zipfile import ZipFile
from fastapi import HTTPException
from openpyxl import Workbook
from reportlab.pdfgen import canvas
from app.services.dispatch_files import file_kind, office_text, service_request


def pdf(lines):
    output=BytesIO()
    writer=canvas.Canvas(output)
    text=writer.beginText(20,800)
    for line in lines:text.textLine(line)
    writer.drawText(text)
    writer.save()
    return output.getvalue()


class DispatchFiles(unittest.TestCase):
    def test_unnamed_clipboard_pdf(self):
        data=pdf(['ServiceChannel','New service request #12345','Tracking Number','12345','Problem Description',
                  'Door will not close.','View Work Order','Location Details','Customer','Example Co',
                  'Address','100 Sample Road','Somewhere CA','Region'])
        self.assertEqual(file_kind('clipboard','application/octet-stream',data),'.pdf')
        fields=service_request(data)
        self.assertEqual((fields['po_number'],fields['customer'],fields['job_notes']),('12345','Example Co','Door will not close.'))
        self.assertIn('100 Sample Road',fields['address'])

    def test_generic_pdf_uses_existing_visual_reader(self):
        self.assertIsNone(service_request(pdf(['Request service at our office'])))

    def test_office_formats(self):
        data=BytesIO()
        with ZipFile(data,'w') as archive:
            archive.writestr('word/document.xml','<document><p><r><t>Replace weather strip.</t></r></p></document>')
        self.assertEqual(office_text(data.getvalue(),'.docx'),'Replace weather strip.')
        data=BytesIO()
        book=Workbook()
        book.active.append(['Site','Sample plaza'])
        book.save(data)
        self.assertIn('Site\tSample plaza',office_text(data.getvalue(),'.xlsx'))
        self.assertEqual(office_text('Notes,Closer'.encode('utf-16'),'.csv'),'Notes,Closer')
        with self.assertRaises(HTTPException):office_text(b'invalid','.docx')


if __name__=='__main__':unittest.main()
