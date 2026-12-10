"""Exercise the office parts conversation and save into a disposable catalog."""
import io
import re
import secrets

from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import expect, sync_playwright
from browser_moses_office_662 import FIXTURE_SERVER, run_fixture

password = secrets.token_urlsafe(22)
pin = str(100000 + secrets.randbelow(900000))
server = re.sub(r"(username='officeqa',name=.*?password=)'[^']+',pin='[^']+'",
                lambda m: m[1]+repr(password)+",pin="+repr(pin), FIXTURE_SERVER)


def check(base, chrome, _):
    label = Image.new("RGB", (960, 200), "white")
    ImageDraw.Draw(label).multiline_text((24, 18), "Manufacturer: Stanley\nModel: MC521",
                                        fill="black", font=ImageFont.truetype("DejaVuSans.ttf", 48))
    png = io.BytesIO()
    label.save(png, "PNG")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width":390,"height":844})
        api = ctx.request
        assert api.post(base+"/auth/login", data={"username":"officeqa","password":password}).ok
        assert api.post(base+"/auth/login-pin", data={"pin":pin}).ok
        page = ctx.new_page()
        page.goto(base+"/ui")
        page.locator("#workspaceMosesBubble").click()
        panel = page.locator("#workspaceMosesPanel")
        send = panel.get_by_role("button", name="Send message", exact=True)
        page.locator("#mosesChatMessage").fill("Could we set up a controller?")
        send.click()
        expect(panel.get_by_text(re.compile("Send the supplier product link"))).to_be_visible()
        panel.locator('input[type=file][accept*=".pdf"]').first.set_input_files(
            {"name":"nameplate.png","mimeType":"image/png","buffer":png.getvalue()})
        send.click()
        panel.get_by_text("Review part", exact=True).click()
        form = panel.locator("form").filter(has=page.get_by_role("button", name="Save catalog part"))
        expect(form.get_by_label("Full part number")).to_have_value("MC521")
        expect(form.get_by_label("Manufacturer")).to_have_value("Stanley")
        assert not api.get(base+"/data/parts?q=MC521").json()["items"]
        form.get_by_label("Description", exact=True).fill("Automatic door controller")
        form.get_by_label("Customer price").fill("125")
        form.get_by_label("Supplier price").fill("85")
        form.get_by_role("button", name="Save catalog part").click()
        expect(panel.get_by_text("Saved to the parts catalog: MC521")).to_be_visible()
        rows = api.get(base+"/data/parts?q=MC521").json()["items"]
        assert len(rows)==1 and rows[0]["manufacturer"]=="Stanley" and rows[0]["store_inquiry_only"]
        assert api.post(base+"/data/parts", data=dict(moses_catalog_draft=True,manufacturer="Stanley",
            part_number="MC521",description="Automatic door controller",price=125,supplier_rate=85)).status==409
        print("Verified conversational intake, captionless label OCR, editable prices, catalog save and duplicate prevention.")
        browser.close()


if __name__ == "__main__":
    run_fixture(server, check)
