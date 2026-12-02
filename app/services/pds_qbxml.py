"""Serialize qbXML so Windows code-page conversions preserve document text."""
from xml.etree import ElementTree as ET


def serialize(root):
    # The Web Connector transfers a string through Desktop's request processor.
    # ASCII character references keep the same bytes across those boundaries.
    header = '<?xml version="1.0" encoding="UTF-8"?><?qbxml version="13.0"?>'
    body = ET.tostring(root, encoding="us-ascii", xml_declaration=False)
    return header + body.decode("ascii")
