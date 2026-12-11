"""Read visible message text without opening attachments or contacting the sender."""
from email import policy
from email.parser import BytesParser
from html.parser import HTMLParser
from io import BytesIO

from fastapi import HTTPException


class MessageHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.hidden += 1
        if tag in ("br", "p", "div", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head") and self.hidden:
            self.hidden -= 1

    def handle_data(self, text):
        if not self.hidden:
            self.parts.append(text)


def html_text(value):
    parser = MessageHTML()
    parser.feed(value)
    return "".join(parser.parts).strip()


def message_text(raw, suffix):
    try:
        if suffix == ".eml":
            msg = BytesParser(policy=policy.default).parsebytes(raw)
            part = msg.get_body(preferencelist=("plain", "html"))
            body = part.get_content() if part else ""
            if part and part.get_content_subtype() == "html":
                body = html_text(body)
            headers = [f"{k}: {msg[k]}" for k in ("From", "To", "Cc", "Date", "Message-ID", "References", "Subject") if msg[k]]
        else:
            import olefile
            with olefile.OleFileIO(BytesIO(raw)) as msg:
                def prop(code):
                    for fmt, encoding in (("001F","utf-16-le"),("001E","cp1252")):
                        stream = "__substg1.0_" + code + fmt
                        if msg.exists(stream):
                            return msg.openstream(stream).read().decode(encoding,errors="replace").rstrip("\0")
                    return ""
                body = prop("1000")
                if not body.strip() and msg.exists("__substg1.0_10130102"):
                    body = html_text(msg.openstream("__substg1.0_10130102").read().decode("utf-8",errors="replace"))
                headers = [f"{label}: {value}" for label, value in
                           (("From",prop("0C1A")),("Subject",prop("0037"))) if value]
        if not isinstance(body,str) or not body.strip():
            raise ValueError()
        return "\n".join([*headers,"",body.strip()])
    except (ValueError, OSError, KeyError, TypeError, IndexError, LookupError, RecursionError) as exc:
        raise HTTPException(422,"Could not read this message body. Open the email and copy its text into dispatch.") from exc
