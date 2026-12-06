import struct
import unittest
from email.message import EmailMessage
from fastapi import HTTPException
from app.services.outlook_intake import message_text


def sample_msg(body):
    # Minimal Outlook compound file with a Unicode body in the regular FAT.
    free, end, fat = 0xffffffff, 0xfffffffe, 0xfffffffd
    header = bytearray(512)
    header[:8] = bytes.fromhex("d0cf11e0a1b11ae1")
    struct.pack_into("<5H",header,24,62,3,0xfffe,9,6)
    struct.pack_into("<9I",header,40,0,1,1,0,4096,end,0,end,0)
    struct.pack_into("<109I",header,76,0,*([free]*108))
    def entry(name,kind,child,sector,size):
        data=bytearray(128)
        label=(name+"\0").encode("utf-16-le")
        data[:len(label)]=label
        struct.pack_into("<HBBIII",data,64,len(label),kind,1,free,free,child)
        struct.pack_into("<IQ",data,116,sector,size)
        return data
    directory=entry("Root Entry",5,1,end,0)+entry("__substg1.0_1000001F",2,free,2,4096)
    table=struct.pack("<128I",fat,end,*range(3,10),end,*([free]*118))
    return header+table+directory.ljust(512,b"\0")+body.encode("utf-16-le").ljust(4096,b"\0")


class OutlookIntake(unittest.TestCase):
    def test_saved_outlook_message(self):
        self.assertIn("Repair the lobby closer",message_text(sample_msg("Repair the lobby closer"),".msg"))

    def test_html_email_and_attachment(self):
        msg=EmailMessage()
        msg["Subject"]="RE: Work order 42"
        msg.set_content("<p>Use the west door.</p><p>Earlier: east door</p><script>ignore()</script>",subtype="html")
        msg.add_attachment(b"other customer",maintype="application",subtype="octet-stream",filename="unrelated.txt")
        text=message_text(msg.as_bytes(),".eml")
        self.assertIn("Work order 42",text)
        self.assertIn("Use the west door.",text)
        self.assertIn("Earlier: east door",text)
        self.assertNotIn("ignore()",text)
        self.assertNotIn("other customer",text)

    def test_unreadable_input(self):
        with self.assertRaises(HTTPException):
            message_text(b"no message file",".msg")


if __name__=="__main__":
    unittest.main()
