"""Role-aware PDS guide assembled from the same view and action registries as chat."""
from app.services.moses_workspaces import VIEWS
from app.services.pds_roles import is_hybrid

CLOSER_SHEET = "https://us.allegion.com/content/dam/allegion-us-2/web-documents-2/InstallInstructions/LCN_4040XP_Series_Pull_Side_Mount_Installation_Instructions_107160.pdf"
KIT_SHEET = "https://www.commandaccess.com/distributors/mlrk1-ar/"
CBRE_PO = "https://mediaassets.cbre.com/-/media/project/cbre/dotcom/global/about/gws-supplier-information/fm-po-terms-and-conditions/honeywell-service-agreement.pdf#page=42"

HARDWARE = [
    ("Closer adjustment by phase","closer adjustment|adjust a door closer|adjust the closer|backcheck|latch speed|sweep speed|slamming",
     "Watch a full cycle and identify the phase: resistance while opening, speed during the main closing swing, or speed at final latch. Check for rubbing and loose mounting before regulating. On an LCN 4040XP with the pull-side installation shown in sheet 28102, controls 1, 2 and 3 govern backcheck, main speed and latch speed respectively. Match the arm and mount to the sheet first. Adjust only the identified control per its diagram and retest latching and closing time. Opening a valve too far can cause leakage. Record the observed before and after behavior.", CLOSER_SHEET),
    ("Hinge, pivot and frame alignment","rubbing|dragging|binding|sagging|hinge wear|door alignment|adjust a door",
     "Identify where the leaf contacts the frame or floor. Record the reveal at head, hinge and latch sides, the condition of mounting points, and whether the symptom changes through the swing. Photograph the rub mark and frame. Establish whether the leaf, pivot, hinge, threshold or frame is moving before selecting an adjustment. Match the hinge or pivot model and mounting substrate to its service instructions.", ""),
    ("Electrical diagram selection","wiring diagram|wiring schematic|wire diagram|pinout|mlrk1-ar",
     "Read the complete device and kit markings, power supply model, connector style and drawing revision. Search the technical library using the full suffix, then open the physical PDF page that shows that combination. Trace supply, transfer and device as labeled there. Record connector labels and site observations. A drawing from a related model cannot establish terminal assignments. Command Access publishes separate instructions for its MLRK1-AR kit.",KIT_SHEET),
    ("Door pair coordination","inactive leaf|active leaf|flush bolt|coordinator|astragal",
     "Identify both leaves and their normal closing sequence. Record which leaf is failing to close or latch, what it contacts and whether a coordinator, astragal or flush bolt is present. Include the opening label, device models and photos of both edges before proposing hardware.", ""),
    ("Automatic door service closeout","activation sensor|presence sensor|automatic door adjustment|operator adjustment|automatic slider",
     "Identify the operator, control revision and sensor models. Record the reported symptom separately from the observed activation and presence-detection behavior. Retrieve the matching service manual and its commissioning checks. Refer unexpected powered movement to the qualified service technician. Record the technician's test result and outstanding items before closing the visit.", ""),
    ("Replacement hardware ordering","replacement closer|replacement hinge|finish code|door handing|order hardware",
     "Use the opening ID, door and frame material, dimensions, hand, application, hardware function, finish and exact catalog variant. For electrified hardware include the documented electrical configuration. Identify what was verified on site and what the supplier still needs to confirm. Attach the relevant photograph or marked manufacturer sheet to the recommendation.", ""),
]
BUSINESS = [
    ("Facilities work orders","cbre|facility manager|facilities work order|not to exceed|nte",
     "Keep the customer's work order, PO, jobsite and authorization ceiling separate from the internal job number. Read the specific customer's instructions for check-in, sign-off and invoice delivery. If the requested scope exceeds the approved amount, record the additional work and request authorization. At closeout match service dates, labor, parts, customer reference and completion evidence. CBRE instructions vary by account; the linked example is one program's order, not a live portal connection.",CBRE_PO),
    ("Service call to invoice","ticket to invoice|call to invoice|dispatch to invoice|service lifecycle|business guide",
     "Start with the caller, site, opening and symptom. Record an unscheduled dispatch in Open Work. After matching the job, assign the day, crew and visit order. At completion record work performed, crew, time and materials. Open Save & Invoice for completed work, or Save & Estimate for proposed additional scope. Verify charges and recipient in the draft, then use the authorized delivery flow. Follow the saved invoice into receivables and reconcile the QuickBooks receipt.", ""),
    ("Quote to purchase to receiving","approved estimate|parts on order|receiving|packing slip",
     "Confirm the accepted scope and exact part variant. Match the supplier and its quote, prepare the PO at supplier cost, then record what actually shipped from the packing slip. Preserve backorders and core returns. Schedule the installation when the required materials and crew are available. Match the supplier bill to the PO and receiving evidence.", ""),
    ("QuickBooks Desktop handoff","quickbooks desktop|web connector|quickbooks mapping|sync queue",
     "Check the office review queue after saving an invoice or PO. Reuse the approved item mapping where it exists. Resolve unmatched charges and parts once, then prepare eligible records for the connector. Use Non-inventory Part for parts and quoted items and Service for services. A queue entry is still pending until the connector returns the transaction result. Investigate a failed or uncertain result before sending again.", ""),
    ("Reception and callback","receptionist guide|phone intake|call intake|on-site contact|call back",
     "Distinguish service, quote, callback and general inquiry. Collect the site, suite or entrance, caller, callback and observed symptom. Use the caller as the site contact unless someone else will meet the crew. Read back corrections once. Save a confirmed service or sales request, give its returned reference and hand scheduling to dispatch. For voicemail or an inquiry, use the message workflow.", ""),
    ("Technician handoff","technician ticket|field ticket|technician handoff|completion to estimate|ticket to estimate",
     "Start from the selected job and opening. Carry forward the verified customer and service address. Split completed work from recommended work. Confirm technicians, times, parts and quantities against the visit. Use the completion and recommendation forms to open the appropriate document draft. Keep unverified quantities or pricing as a question for the office.", ""),
]

VIEW_NOTES = {
    "productivity":"Compare the selected period and open its supporting work records.",
    "employee-activity":"Review recorded activity by employee and date in the scope your account permits.",
    "job-log":"Look up the monthly job number and open its linked customer or dispatch ticket.",
    "estimates":"Prepare proposed scope and quantities; review pricing and delivery against the customer record.",
    "invoices":"Draft completed work by visit, verify billing contact and reference, then review delivery.",
    "orders":"Select a supplier, verify its part numbers and cost, then track order and receiving.",
    "parts":"Check the exact catalog variant, supplier cost, selling price, availability and core return.",
    "suppliers":"Open the supplier profile and related purchasing records before requesting a quote.",
    "customers":"Verify the billing customer, service address and on-site contact separately.",
    "documents":"Retrieve the saved document and verify its job, customer or supplier association.",
    "door-records":"Choose the site and opening to trace visits, photographs and completed field forms.",
    "receipts":"Upload the receipt, review its category and line allocation, then submit it for office review.",
    "timecard":"Record start, finish and lunch, then verify and save the entry.",
    "time-off":"Enter the dates and type of leave, check the request and submit it.",
    "receivables":"Review linked invoice balances, due dates and eligible customer reminders.",
    "payables":"Review supplier commitments alongside PO, receiving and payment evidence.",
    "bills":"Match the supplier bill to supporting documents before recording a payment.",
    "tax":"Open a report figure to inspect the invoice lines and records behind it.",
    "quickbooks":"Resolve unmapped items, prepare the eligible queue and verify the connector result.",
    "receptionist":"Review confirmed calls, inquiries, callback numbers and saved intake references.",
    "technical":"Match manufacturer and exact model to the document and physical page for that opening.",
}


def available_views(request):
    role="hybrid" if is_hybrid(request) else request.state.auth_role
    return [{"name":entry[0],"key":key,"guide":VIEW_NOTES.get(key,"Open the workspace to review its records.")}
            for key,entry in VIEWS.items() if role in entry[3]]


def pds_directory(request,catalog=None):
    from app.services.moses_pds_office_613 import capabilities
    role="hybrid" if is_hybrid(request) else request.state.auth_role
    views=available_views(request)
    sections=["Workspaces you can open in chat\n"+"\n".join(row["name"]+" — "+row["guide"] for row in views),
              "Field work\nCalendar and Open Work, assigned to-dos, job tickets and visit history, completion and recommendation forms, sign-offs, takeoffs, receipts and time reporting."]
    if role in {"lead","hybrid","office","office_admin"}:
        sections.append("Job flow\nCreate intake, match customer and contact, record the opening, then prepare an estimate or invoice from the visit.")
    if role in {"office","office_admin"}:
        sections.append("Office workflow\nAssign open work, review schedule and reminders, follow customer and supplier documents, reconcile receivables and payables, and review reports within their access controls.")
    if role in {"office","office_admin"}:
        sections.append("People and reporting\nUse Employee Activity and Productivity for operational review. Payroll, sales roll-ups and sales tax use office access and applicable unlocks. Review time cards, leave, holidays and payroll exports in the corresponding office screens.")
    if role=="office_admin":
        sections.append("Administration\nManage users and roles, data imports, business settings, document defaults, accounting connections and notification setup. Verify imported records before committing a migration.")
        if catalog is None:catalog=capabilities(request)
        sections.append("Office assistant tools\nSearchable records: "+", ".join(catalog.get("read_only_collections",[]))+".\nApproval actions: "+", ".join(catalog.get("existing_approval_actions",[]))+".")
    return "\n\n".join(sections)
