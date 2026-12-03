"""New-customer CSV imports retain their reviewed AP and CC header mapping."""

from test_pds_import_batches_600 import commit, customer_store, isolated, stage_customers


def test_new_customer_batch_maps_ap_and_cc_and_preserves_contact(isolated):
    request, _, _ = isolated
    customer_store(request)
    raw = [
        {
            "Company Name": "New Site LLC",
            "Email": "site@example.test",
            "Main Email": "ap@example.test",
            "CC Email": "copy@example.test; ap@example.test",
        }
    ]
    staged, _ = stage_customers(request, raw)
    assert staged["mapping"]["Main Email"] == "invoice_email"
    assert staged["mapping"]["CC Email"] == "invoice_cc"
    assert commit(request, staged)[0]["added"] == 1
    account = next(
        r for r in request.app.state.crm_store.list_customers() if r["company_name"] == "New Site LLC"
    )
    assert (account["email"], account["invoice_email"], account["invoice_cc"]) == (
        "site@example.test",
        "ap@example.test",
        "copy@example.test",
    )
