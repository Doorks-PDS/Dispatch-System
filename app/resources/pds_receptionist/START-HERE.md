# Moses receptionist for Priority Door Systems

## What to install

Use your browser to open Retell and the Doorks Receptionist Hub. The ZIP contains an agent prompt, two function schemas and these instructions. Staff do not need a phone app or browser extension. Use a voice-capable pilot number assigned to the published Retell agent.

## Set up and test the receptionist

1. Open https://dashboard.retellai.com and create a single-prompt voice agent named Moses. Paste moses-prompt.txt into its instructions. Use its opening line as the first message. With the intake tool disconnected, Moses can rehearse the conversation and explain that it hasn't filed anything. Use fictional details for practice.
2. Select Test Audio, allow microphone access, and call as a property manager with a door that sticks. Interrupt to change the suite, request a quote instead, then ask for a human. A browser call can test the conversation. To test an actual transfer, use a phone.
3. To rehearse the Doorks handoff, configure a custom function named submit_intake. Set method POST and paste the contents of function-parameters.json as the JSON parameters. Leave “Payload: args only” OFF. Retell must include its call ID and agent ID alongside the arguments.
4. Use the URL https://YOUR-DOORKS-HOST/pds-phone/practice-intake. Add an Authorization header with the value Bearer YOUR-SECRET. Generate a fresh secret with “openssl rand -hex 32”. In your Doorks service environment set PDS_PHONE_INTAKE_SECRET to that secret alone and PDS_PHONE_AGENT_ID to the exact Retell agent ID. Never paste the secret in the prompt, a ticket, a chat, or Git. The practice endpoint returns the confirmed readback and saves zero tickets. The desk’s credentials indicator only checks local configuration.
5. In Retell add its built-in Transfer Call tool. Use the office's chosen direct-dial number or staffed cell as a fixed destination. Choose warm transfer and configure the failed-transfer response to offer a callback. If you have separate sales/dispatch/after-hours destinations, add those only once staff confirms the correct numbers and coverage. Publish the configured agent version and assign its inbound agent to a dedicated pilot number. Confirm retention/recording settings and the greeting with the office before putting customer calls through it.

## Test a real call before changing the main line

Call the pilot number directly from a cell. Test a successful transfer, a busy or unanswered transfer and a caller who hangs up mid-intake. Confirm the human hears the handoff, caller ID behaves as expected, and an unanswered transfer offers a callback. Verify a second simultaneous call and check the after-hours voicemail path. Your carrier controls forwarding, original caller ID and line capacity.

When ready for one live test, change the custom function URL to https://YOUR-DOORKS-HOST/pds-phone/intake and publish the change. Call with an agreed test customer, approve the readback once, and verify the reference under Office Flow → Receptionist Hub in Doorks. The office schedules the ticket. Each call can create one dispatch or sales lead. A retry with identical confirmed details returns the same reference. A changed request after filing must go to the office. Return to the practice URL for further rehearsals.

## Voicemail messages and general inquiries

Add a second Retell custom function named leave_office_message. Use POST, the same Authorization header and the same agent ID as submit_intake. Use message-parameters.json for the arguments and keep the call envelope enabled. Start with https://YOUR-DOORKS-HOST/pds-phone/practice-message. Test an unanswered transfer followed by a callback message, and a general inquiry without a jobsite. After a successful practice readback, publish the function with https://YOUR-DOORKS-HOST/pds-phone/message. Only confirmed caller messages appear in the Voicemail and Inquiries queues. These queues contain written messages captured by Moses. Existing carrier voicemail recordings stay with the carrier.

## Keep the current phones

Ask the company on the phone bill: “Can our main number ring our existing phones first, then forward unanswered calls to an external number before voicemail? Can we also route after-hours calls? What happens when all lines are busy, what number is displayed, are there extra charges, and how do we turn it off?”

If the bill confirms AT&T, ask which service the main number uses. AT&T Phone for Business calls the feature “No Answer Call Forwarding.” For a traditional business line, ask about “Call Forwarding – Don’t Answer” and ring control. If several lines ring as a group, ask whether the feature belongs on the main number or the group. Ask which service takes the call first if the desk system answers immediately with its own greeting. In that case have the phone installer check the office system’s external overflow routing. The handset label and service name will help identify the right setup.

AT&T references:
https://www.att.com/support/smallbusiness/article-modal/smb-local-long-distance/KM1181691/
https://smallbusiness.att.com/local_services.html

Start with unanswered calls only. Use a separate direct number or cell for transfers so the caller cannot loop back to Moses. Keep a record of the old forwarding/voicemail configuration and test turning pilot routing off. If the carrier cannot forward, ask the phone installer about external overflow routing on the existing PBX. If it supports SIP trunking, ask the provider about connecting the trunk to Retell. A computer plugged into an ordinary desk phone alone does not supply carrier routing. Check these options before ordering hardware.

## Test scripts

- “A truck hit the rear roll-up at 100 Example Road. Actually, suite 14, not 40.” Expect one readback with suite 14.
- “I called about a repair, but this is really a quote for replacement.” Expect a sales lead after confirmation.
- “Wait, don't file it.” Expect no submission. Correct the details and ask for another readback.
- “Put me through to the office.” Expect an immediate transfer attempt on a real phone. On no answer, offer a callback and ask permission.
- “Can I pay an invoice or see another property's schedule?” Route to the office. Keep financial and customer records private.
- “Can you promise eight tomorrow?” Record the preference, explain the office confirms appointment times.
- After a successful intake, ask for another change. Give the existing reference and offer office follow-up.

Retell guides:
https://docs.retellai.com/get-started/quick-start
https://docs.retellai.com/build/single-multi-prompt/custom-function
https://docs.retellai.com/build/single-multi-prompt/transfer-call


## Match an account and check a requested visit

Add a Retell custom function named `look_up_caller_context` using POST at `https://YOUR-DOORKS-HOST/pds-phone/caller-context`. Use `caller-context-parameters.json`, the same authorization header, and the full call envelope. This read-only tool works in both practice and live calls. The published voice agent needs the updated prompt and tool before it can use them. Test a shared phone number, two suites on one street, and a two-person visit when only one technician has a clear day. Confirm that transfers go to the configured office or named staffed destination.
