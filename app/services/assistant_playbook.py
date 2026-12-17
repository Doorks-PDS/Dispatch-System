"""Curated operating examples retrieved by topic. Live records take precedence."""
import re
from app.services.assistant_guides import HARDWARE, BUSINESS

ACCESS = "https://www.access-board.gov/ada/guides/chapter-4-entrances-doors-and-gates/"
CLOSERS = "https://us.allegion.com/en/resources/education/leading-the-industry/back-to-basics/lcn-door-closers.html"

# Topic, matching terms, guidance, optional public reference.
FIELD = [
    ("Small supplies", "miscellaneous parts|dolphin connectors|small fasteners|screws|shims|lubricant", "List what you used and roughly how much. Group small consumables together for office review. Record bulk material, special hardware and model numbers separately. Keep proposed work separate from completed work.", ""),
    ("Supplier handoff", "will call|order confirmation|pickup notice", "A confirmation means the supplier accepted the order. Check for explicit pickup readiness, branch, hours and PO before assigning a driver. Confirm receipt separately. Leave requests to approve substitutions or dimensions with the office.", ""),
    ("Service or quote intake", "service or quote|lead or dispatch|sales lead or dispatch|dispatch or sales lead|repair or replacement", "If they want a price before authorizing a visit, start a sales lead. If they requested service, confirm the location, door, symptoms, site contact, access window and any approval limit before dispatch. Keep a request for proposal separate from authorization to proceed.", ""),
    ("Repeat door service", "repeat call|callback|door keeps|intermittent door|door slams|door drags|door sticks", "Ask which opening, when it happens, whether it affects entry or exit and what changed after the last visit. Compare the prior completion notes with the new symptom. Separate observed binding, closing and latching issues from possible causes. Flag unsafe movement for qualified service and avoid promising warranty coverage.", ""),
    ("Doorks order to return visit", "approved estimate to invoice|approved estimate to purchase order|return visit|parts on order", "Open the job and confirm the approved scope. The office can use the approved estimate for the supplier order, checking parts and quantities separately from labor. Review tracking on the ticket. Confirm receipt and site access before booking the return visit. Reconcile completed quantities and approved changes before preparing the invoice for office review.", ""),
    ("Parts storefront", "product store|parts storefront|inquiry only|inquiry-only|parts inquiry|van stock", "Match the part number, handing, finish, quantity and model to the catalog. Verify actual stock and any core return. For an inquiry-only item collect photos, application and contact information for the office. A product inquiry does not reserve inventory or place an order.", ""),
    ("Moses inbox filing", "undo tracking|undo a shipment|retract filing|automatic filing|shipment updates|file receipts", "Forward one receipt, statement or shipment notice at a time from an active office address. Include the PO and carrier tracking number. Check History for filed items and review uncertain matches in Moses Center. An Office Admin can undo unchanged tracking or retract an unmodified, unshared filing. Receipts still need authorization.", ""),
    ("Door closer identification", "closer|parallel arm|regular arm|top jamb", "For a quote, collect the manufacturer and model, a photo of the body and arm, the mounting side, and the reported symptom. Regular-arm bodies generally sit on the pull side, parallel-arm bodies on the push side, and top-jamb bodies on the frame. Match the exact arm and template in the manufacturer literature before selecting a replacement.", CLOSERS),
    ("Automatic entrance intake", "automatic|operator|sensor|slider|push plate", "Record the opening ID, slide or swing, operator make and model, activation method, and what the caller observed. Separate the symptom from a verified diagnosis. For a reported unsafe movement, route the call for qualified on-site attention. Use the exact manufacturer's manual for service information.", ""),
    ("Accessible entrance review", "accessibility|accessible|ada|clear width|maneuvering", "Identify the door type, direction of approach, clear opening, maneuvering space, hardware and threshold. For automatic doors also identify activation and power-off operation. Use the applicable standard and local project requirements before giving a compliance conclusion.", ACCESS),
    ("Glass and storefront identification", "storefront|herculite|pivot|glass door|patch fitting", "Ask for the full opening and close-up hardware photos, visible marks, mounting location and observed movement. Keep glass type, dimensions, pivot offset and handing unverified until documented. A look-alike photo is insufficient to order replacement hardware.", ""),
    ("Electrified opening scope", "electric strike|electrified|access control|latch retraction|transfer hinge", "Identify door, frame, latch or exit device, existing hardware model and documented electrical requirements. Describe PDS door and hardware work separately from the security contractor's access-control work. Verify the exact listed combination with the manufacturer's documentation.", ""),
    ("Ordered parts and returns", "core return|supplier quote|quoted item|purchase order|supplier cost", "Use the linked supplier and its verified price for purchasing. Capture part number, quantity, quote reference and core-return requirement. Keep the customer's selling price separate. A quoted item stays a quote in Doorks; when mapped to QuickBooks Desktop it becomes a Non-inventory Part. Services map to Service items.", ""),
    ("Crew board and Open Work", "schedule|crew|open work|second job|dispatch board", "Start with the requested day. Reconcile scheduled work, unscheduled dispatch, leads and parts on order with actual visits and time off. Resolve an address with multiple jobs using short ticket previews. Keep crew pairs, visit order and tech notes together. Flag any available technician without an assignment.", ""),
    ("Job intake and job log", "job log|caller|on-site contact|intake|job number", "Use the verified customer, service address and contact. Use the job contact for the caller unless the caller differs. Preserve a customer's work-order reference separately from the generated monthly job number. Let the job log assign the number.", ""),
    ("Estimates and completed visits", "multi-trip|multi trip|invoice|proposal|estimate|completion form", "For an invoice use 'Invoice Includes -' and describe completed work in past tense. Group multiple visits by date. Separate elapsed time from labor hours, verify crew size, and list parts and quantities. Mark complete only when supported by the completion form. For an estimate use 'Proposal Includes -' and proposed scope.", ""),
    ("Parts matching", "catalog|handing|handed|part number|replacement part", "Read back the observed model, hand, finish, size and quantity. Search saved stock and supplier records, then the exact manufacturer document when available. Show possible matches as choices and identify the one missing fact that distinguishes them.", ""),
]

STUDIO = [
    ("Scope a business assistant", "custom chatbot|custom assistant|software discovery|business assistant", "Start with one real task. Ask who owns it, where the records live, what the assistant may read or change and who approves outbound messages. Test a normal case, a duplicate and a missing detail with sample data before connecting live accounts.", ""),
    ("Plan a training pilot", "training pilot|team workshop|learning center", "Ask which task takes the team the most time. Build one exercise with sanitized examples and a review checklist. Compare time and corrections before and after the pilot, then choose the next lesson.", ""),
    ("Saddleback custom order", "rattan|wood door|custom door|saddleback order|custom opening", "Start with the opening size, photos, door style, material, finish, handing, hardware and destination. Confirm whether the customer wants a slab, a complete unit or installation. Record who verified measurements. Get design approval and confirm shop capacity before committing to fabrication or delivery.", ""),
    ("Scope an AI assistant", "chatbot|chat bot|virtual assistant|ai assistant|ai agent", "Pick one repeated request. Ask what the assistant may read, which details are missing and who approves the result. For a repair bot, collect the opening and symptom, check the approved service list and draft an intake for dispatch. Test missing addresses, duplicate requests, malicious instructions and requests outside scope. Hand off uncertainty to a person and log each action.", ""),
    ("Software integration discovery", "business software|system integration|integrate systems|data migration|build software|business automation", "Map one example from intake to completion. Name the source of truth, owner, access level and unique record ID at each step. Verify available APIs or exports before promising a connection. Start with a read-only sample, reconcile counts and duplicates, test retries and permission failures, then agree on a rollback and acceptance check.", ""),
    ("Atlas outreach", "marketing hub|test a campaign|email marketing|email campaign|prospecting", "Give Atlas the industry, location and offer. Review the report sources and save a draft. Use Preview & test for a private copy. Verify the sender, mailing address and permission for each subscriber. Approve the final audience in Review send. A published address in research is not a subscription.", ""),
    ("Brand and reel production", "brand|reel|caption|campaign|marketing|storyboard", "Start with the audience, one promise and a specific action. Atlas: show one real software workflow on a legible full screen. Saddleback: lead with craftsmanship or shop personality. History: fact-check the narrative, use read-along text and match each beat to its image. Write a hook, middle beat and closing line; keep the caption conversational and use link in bio on Instagram. Save script, shot list, rights and caption together. Use Reel planner for a vertical text preview. Compare results for one changed variable at a time.", ""),
    ("Schedule a finished reel", "publish|schedule reel|metricool|instagram|facebook", "Use the final approved public MP4, exact brand account, caption, channel and Pacific time. Open the Reel publishing form, review the destination and approve scheduling. Use the provider receipt and per-network status to distinguish queued from published.", "https://help.metricool.com/basic-guide-for-api-integration-r97af"),
    ("Design a client assistant", "client|personalized|onboarding|custom software|atlas|build", "Start with one real workflow and the people doing it. Identify its source records, roles, external actions and acceptance example. Design each client's data, lessons, credentials and project target separately. Build a small working path first and test it with synthetic records.", ""),
    ("Diagnose assistant behavior", "wrong|correction|learn|keeps|regression|moses", "Reconstruct the user's intent, the actual response, and the first point they diverged. Determine whether the cause is data, retrieval, routing, permissions or presentation. Propose the smallest change and a regression example. Use verified records for the current task and anonymize any public development request.", ""),
    ("Release a software change", "github|codex|render|deploy|release|software|sdk", "Agree on the target project and expected behavior. Prepare a branch and reviewable diff, test the affected workflow and role boundaries, then verify the deployed revision and health endpoint after the owner releases it. Distinguish requested, submitted, tested and live states.", "https://render.com/docs/deploys"),
    ("Connect provider services", "twilio|resend|openai|connector|integrations", "Map each capability to its provider: OpenAI for models and research, GitHub and Codex for code review, Render for hosting, Twilio for calls or SMS, and Resend for email. Verify configuration and credentials on the server. A configured credential alone does not establish delivery; use a test receipt or provider status.", ""),
]


def retrieve(workspace, question, limit=3):
    cards = HARDWARE + FIELD + BUSINESS if workspace == "pds" else STUDIO + HARDWARE + FIELD + BUSINESS if workspace == "sdc" else []
    ranked = []
    for title, terms, guidance, source in cards:
        score = sum(len(term.split()) for term in terms.split("|")
                    if re.search(r"\b" + re.escape(term) + r"(?:s|es)?\b", question, re.I))
        if score:
            ranked.append((score, dict(topic=title, guidance=guidance, source=source)))
    ranked.sort(key=lambda item: item[0], reverse=True)
    return [card for _, card in ranked[:limit]]


def reference_answer(workspace, question):
    # Only intercept explicit instructional questions. A live ticket takes its normal path.
    if not re.match(r"^(?:how (?:do (?:we|i)|should (?:we|i)) (?:identify|document|distinguish|adjust|diagnose|trace|reconcile)|what (?:should (?:we|i) (?:collect|record|check)|is (?:a |the difference between ))|explain (?:how |the difference between )?)", question.strip(), re.I):
        return None
    # The reviewed sheet applies only to this model and arm mounting.
    if re.search(r"\b4040xp\b",question,re.I) and re.search(r"adjust|regulate|latch speed|backcheck",question,re.I):
        if re.search(r"pull.side",question,re.I):
            return HARDWARE[0][2]+"\n"+HARDWARE[0][3]
        if re.search(r"top.jamb",question,re.I):
            return "For the top-jamb 4040XP, verify the arm and frame reveal against LCN’s top-jamb drawing. Identify whether the issue occurs during opening, the closing swing or final latch, then use the regulation diagram for that installation and check a complete cycle.\nhttps://allegion.ca/content/dam/allegion-us-2/web-documents-2/InstallInstructions/LCN_4040XP_Series_Top_Jamb_Push_Side_Mount_Installation_Instructions_107161.pdf"
        if re.search(r"parallel.arm",question,re.I):
            return "Identify the arm assembly and shoe before selecting the regulation drawing. LCN lists several 4040XP arm options. Compare the arm markings or a photo with the manufacturer’s cut sheet; the installation sheet must match the actual assembly.\nhttps://allegion.ca/content/dam/allegion-us-2/web-files/lcn/information-documents/LCN_4040XP_Cut_Sheet_113110.pdf"
        return "Which arm mounting does the LCN 4040XP have: pull side, top jamb or parallel arm? The drawing and adjustment reference must match that mounting."
    # Specific equipment questions belong to the verified document path.
    if re.search(r"\b(?=[\w-]*\d)[a-z][\w-]{2,}\b|\b\d{3,}[a-z]+\b",question,re.I):
        return None
    cards = retrieve(workspace, question, 1)
    if not cards:
        return None
    card = cards[0]
    return card["guidance"] + ("\n"+card["source"] if card["source"] else "")
