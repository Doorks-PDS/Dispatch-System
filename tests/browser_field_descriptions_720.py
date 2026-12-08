"""Select field paperwork, regenerate each document, and read the saved PDF in a disposable PDS job."""
import re
import subprocess

from playwright.sync_api import expect, sync_playwright
from browser_document_integrity_719 import SERVER, TEST_PASSWORD, TEST_PIN
from browser_moses_office_662 import run_fixture


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        ctx = browser.new_context(viewport={"width": 1360, "height": 920})
        api = ctx.request
        assert api.post(base + "/auth/login", data={"username":"documentqa", "password":TEST_PASSWORD}).ok
        assert api.post(base + "/auth/login-pin", data={"pin":TEST_PIN}).ok
        job = next(j for j in api.get(base + "/calendar/jobs").json()["jobs"] if j["customer"] == "Futuristics Machine")
        forms = [
            {"id":"bay","door_location":"Truck bay","door_type":"Roll Up","form_date":"2026-12-07",
             "technician_name":"Field One","time_in":"08:00","time_out":"09:00","form_kind":"completion",
             "tech_notes":"PM’d both shutters. Cycled each curtain three times. We recommend replacing 2x guide rollers."},
            {"id":"engine","door_location":"Engine bay","door_type":"Roll Up","form_date":"2026-12-07",
             "technician_name":"Field Two","time_in":"08:00","time_out":"09:00","form_kind":"completion",
             "tech_notes":"Traced the intermittent signal to the photo eye. Quote to replace the photo eye."},
        ]
        assert api.put(base+"/calendar/jobs/"+job["id"],data={"status":"Complete/Quote","completion_forms":forms}).ok
        page = ctx.new_page()
        page.set_default_timeout(9000)
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        for kind, expected, other, excluded in (
            ("invoice","preventive maintenance","intermittent signal","guide rollers"),
            ("estimate","2x guide rollers","photo eye","preventive maintenance"),
        ):
            page.goto(base+"/ui")
            page.locator("#navAllJobs").evaluate("button => button.click()")
            page.locator(".jobrow").filter(has_text=job["customer"]).first.click()
            page.locator(".drawer").last.get_by_role("button",name=kind.capitalize(),exact=True).click()
            page.locator("#doc_source_form").select_option("idx:0")
            body = page.locator("#doc_work")
            expect(body).to_have_value(re.compile(expected,re.I))
            expect(body).not_to_have_value(re.compile(other,re.I))
            text = body.input_value()
            assert text.startswith("Invoice Includes -" if kind=="invoice" else "Proposal Includes -")
            assert "\n\n" in text and "\nDescription\n" not in text
            assert other not in text.lower() and excluded not in text.lower()
            if kind=="invoice":
                assert text.endswith("***** JOB COMPLETE *****")
            else:
                assert "Please allow 1-3 weeks" in text
            page.locator("#doc_source_form").select_option("idx:1")
            expect(body).to_have_value(re.compile(other,re.I))
            assert expected not in body.input_value().lower()
            body.fill("My reviewed wording.")
            page.locator("#doc_source_form").select_option("idx:0")
            expect(body).to_have_value("My reviewed wording.")
            page.locator("#doc_auto_fill").click()
            expect(body).to_have_value(re.compile(expected,re.I))
            page.locator("#doc_completed_by").select_option(label="Document QA")
            page.locator("#doc_terms").select_option("Net 30")
            page.locator("#doc_tax_rate_select").select_option("government")
            with page.expect_response(lambda r:r.url.endswith("/documents/"+kind) and r.request.method=="POST") as result:
                page.locator("#doc_generate").click()
            assert result.value.ok, result.value.text()
            saved = result.value.json()["doc"]
            assert expected in saved["work"].lower()
            pdf = api.get(base+"/documents/download/"+saved["filename"])
            assert pdf.ok
            printed = subprocess.run(["pdftotext","-","-"],input=pdf.body(),capture_output=True,check=True)
            text = " ".join(printed.stdout.decode().lower().split())
            assert expected in text and excluded not in text and other not in text
            page.goto(base+"/ui")
            page.get_by_role("button",name="Business Hub",exact=False).first.click()
            label = "Invoices" if kind == "invoice" else "Estimates"
            page.locator("#pdsBusinessCards").get_by_text(label,exact=True).click()
            page.locator(".jobrow").filter(has_text=saved["number"]).get_by_role("button",name="Edit",exact=True).click()
            expect(page.locator("#doc_work")).to_have_value(saved["work"])
            page.locator("#doc_source_form").select_option("idx:1")
            expect(page.locator("#doc_work")).to_have_value(saved["work"])
            page.locator("#doc_auto_fill").click()
            expect(page.locator("#doc_work")).to_have_value(re.compile(other,re.I))
            assert api.get(base+"/documents",params={"type":kind}).json()["items"][0]["work"] == saved["work"]
        assert not errors, errors
        browser.close()
        print("Invoice and estimate passed from selected field form through saved PDF.")


if __name__ == "__main__":
    run_fixture(SERVER,check)
