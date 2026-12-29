"""Check real Moses hit targets while editing PDS documents on a disposable server."""

from browser_document_integrity_719 import (
    SERVER,
    TEST_PASSWORD,
    TEST_PIN,
    open_blank_document,
)
from browser_moses_office_662 import run_fixture
from playwright.sync_api import expect, sync_playwright


def capture(page, directory, label):
    if directory:
        expect(page.locator("#doorks-operation-feedback")).to_be_hidden()
        page.screenshot(path=directory / (label + ".png"))


def use_moses(page, label, screenshots=None, *, expand_chat=False, escape=False):
    launcher = page.locator("#workspaceMosesBubble")
    panel = page.locator("#workspaceMosesPanel")
    message = panel.locator("#mosesChatMessage")
    close = panel.get_by_role("button", name="Close Moses", exact=True)
    send = panel.get_by_role("button", name="Send message", exact=True)
    expect(panel).to_be_hidden()
    # Check pointer reachability without starting voice capture or sending anything.
    page.locator("#mosesQuickOrb").click(trial=True)
    launcher.click()
    expect(panel).to_be_visible()
    assert panel.evaluate("""panel=>{
        const rect=panel.getBoundingClientRect();
        const tools=document.querySelector('.second-screen:not([hidden])');
        const limit=tools ? tools.getBoundingClientRect().left : innerWidth;
        return rect.left>=-1 && rect.top>=-1 && rect.right<=limit+1 && rect.bottom<=innerHeight+1;
    }"""), label
    message.click()
    expect(message).to_be_focused()
    text = "Can you review the parts for the north entry?"
    message.fill(text)
    capture(page, screenshots, label + "-moses")
    send.click(trial=True)
    if expand_chat:
        panel.get_by_role("button", name="Expand Moses chat", exact=True).click()
        expect(page.locator(".second-screen")).to_be_hidden()
        expect(message).to_have_value(text)
        message.click()
        send.click(trial=True)
        close.click(trial=True)
        panel.get_by_role("button", name="Restore compact chat", exact=True).click()
        expect(page.locator(".second-screen")).to_be_visible()
    if escape:
        message.press("Escape")
    else:
        close.click()
    expect(panel).to_be_hidden()
    expect(launcher).to_be_visible()


def check_actions(page, editor, purchase, phone, label, screenshots):
    scroller = editor if purchase else editor.locator(":scope > .drawer-bd")
    scroller.evaluate("el=>el.scrollTop=el.scrollHeight")
    if phone:
        area = scroller.bounding_box()
        dock = page.locator(".moses-quick-dock").bounding_box()
        assert area["y"] + area["height"] <= dock["y"] + 1, (label, area, dock)
    selectors = ("upoSave", "upoCancel") if purchase else ("doc_generate", "doc_save_email", "doc_cancel")
    for target in selectors:
        editor.locator("#" + target).click(trial=True)
    capture(page, screenshots, label + "-actions")


def exercise(page, base, kind, phone, screenshots):
    page.goto(base + "/ui")
    page.locator("#navEstimateInvoice").evaluate("b=>b.click()")
    open_blank_document(page, kind)
    purchase = kind == "purchase_order"
    label = kind + ("-phone" if phone else "-desktop")
    editor = page.locator("#upoEditor:visible" if purchase else ".billing-drawer:visible")
    field = editor.locator("#upoLines [data-key=description]" if purchase else "#doc_work").first
    description = (
        "Heavy-duty closer" if purchase else "Replace the north entry closer and verify latching."
    )
    field.fill(description)
    tools = page.locator(".second-screen")
    if not phone and not purchase:
        # Blank estimates and invoices open All Jobs in the adjacent workspace.
        expect(page.locator("#pdsSecondFrame")).to_be_visible()
    editor.get_by_role("button", name="Expand editor to full screen").click()
    collapse = editor.get_by_role("button", name="Collapse editor to side panel")
    expect(collapse).to_be_visible()
    if not phone:
        if purchase:
            # Purchase orders have their own catalog. Open the adjacent workspace explicitly.
            page.get_by_role("button", name="Open workspace tools", exact=True).click()
        expect(tools).to_be_visible()
        use_moses(page, label + "-split", screenshots, expand_chat=True)
        if not purchase:
            secondary = page.frame_locator("#pdsSecondFrame")
            expect(secondary.locator(".moses-quick-dock")).to_be_hidden()
        expect(field).to_have_value(description)
        tools.get_by_role("button", name="Expand", exact=True).click()
        expect(tools.get_by_role("button", name="Split view", exact=True)).to_be_visible()
        use_moses(page, label + "-wide", screenshots, escape=True)
        expect(field).to_have_value(description)
        tools.get_by_role("button", name="Collapse", exact=True).click()
    expect(tools).to_be_hidden()
    use_moses(page, label, screenshots)
    expect(collapse).to_be_visible()
    expect(field).to_have_value(description)
    check_actions(page, editor, purchase, phone, label, screenshots)
    collapse.click()
    expect(editor.get_by_role("button", name="Expand editor to full screen")).to_be_visible()
    use_moses(page, label + "-compact", escape=True)
    expect(field).to_have_value(description)
    print(label, "expanded and compact builders preserved the unsaved text.", flush=True)


def check(base, chrome, screenshots):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome, args=["--no-sandbox"])
        for phone in (False, True):
            ctx = browser.new_context(
                viewport={"width": 390 if phone else 1400, "height": 880}, has_touch=phone
            )
            ctx.set_default_timeout(12000)
            ctx.set_default_navigation_timeout(60000)
            expect.set_options(timeout=12000)
            assert ctx.request.post(
                base + "/auth/login", data={"username": "documentqa", "password": TEST_PASSWORD}
            ).ok
            assert ctx.request.post(base + "/auth/login-pin", data={"pin": TEST_PIN}).ok
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda exc, errors=errors: errors.append(str(exc)))
            for kind in ("estimate", "invoice", "purchase_order"):
                exercise(page, base, kind, phone, screenshots)
                assert not errors, (kind, errors)
            ctx.close()
        browser.close()


if __name__ == "__main__":
    run_fixture(SERVER, check)
