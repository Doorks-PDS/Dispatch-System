// Original, fictional exercises. The choices support discussion and carry no course credit.
window.ATLAS_CASES = [
  {
    id: "market",
    course: "AI202",
    area: "Market research",
    title: "Where should the next class open?",
    minutes: 12,
    outcome: "Turn conflicting demand signals into a presale with a clear booking rule.",
    role: "Program director",
    brief: "Your cooking school wants to test a new neighborhood. Two kitchens are available for a Saturday pasta class.",
    principle: "Distinguish a vote from a purchase. Divide holds by visitors to compare response rates. If the audiences differ, test both offers with the same group.",
    evidence: [
      { label: "Newsletter poll", text: "The photo poll omitted prices. Of 100 readers, 72 preferred West and 28 preferred East." },
      { label: "Refundable $5 holds", text: "West drew 18 holds from 180 paid ad visitors. East drew 12 from 60 visitors who came through the alumni group." },
      { label: "Owner’s terms", text: "Each kitchen seats 20 on the same Saturday. We can book one. We need 14 paid seats at $65 by Friday at noon. Refund everyone whose class doesn’t run." }
    ],
    draft: "West won the poll and drew 50% more deposits. Its 18 reservations clear the 14-seat minimum. Sign the rental agreement today.",
    question: "What would give the owner the strongest basis for a booking?",
    options: [
      { text: "Reserve West. Two different measures favor it.", correct: false, feedback: "The vote was unpriced and the $5 holds were refundable. Neither tells you how many people will pay $65." },
      { text: "Offer both locations to the same list at $65 with the same deadline.", correct: true, feedback: "This tests actual demand at full price. Count paid seats separately for each site." },
      { text: "Reserve East. It converted twice as many visitors per hundred.", correct: false, feedback: "East drew 20% against West’s 10%. Alumni may already trust the school, so you can’t isolate the effect of location." }
    ],
    artifact: "Presale plan",
    task: "Write the owner a short recommendation. Include the competing signals, the test and what happens if both sites qualify or neither does.",
    rubric: [
      "I calculated both hold rates and named the audience difference.",
      "Both sites get an equal offer with clear refund terms.",
      "I set a threshold, a deadline and a tie rule."
    ],
    example: "West led the poll. East converted 20% of alumni visitors versus West’s 10% from ad traffic. Send both $65 options together, rotate their order and disclose refunds. At noon Friday, cancel both if neither reached 14 paid seats. Otherwise book the site with more sales. In a tie, choose the first to reach 14. Refund all canceled seats.",
    prompt: "Tabulate the audience, action, count and denominator for each supplied signal. Flag differences that could explain the result. Design a presale. Distinguish stated rules from proposed ones.",
    discussion: "Which recommendation changes if alumni are the only audience the school plans to serve?",
    transfer: "Take one demand forecast to your next planning meeting. Label each input as interest, a deposit or a completed sale."
  },
  {
    id: "sales",
    course: "AI201",
    area: "Sales and marketing",
    title: "Can we put that in the headline?",
    minutes: 10,
    outcome: "Rewrite an AI sales pitch so the customer can tell exactly what the offer includes.",
    role: "Marketing lead",
    brief: "Your proposal-writing app is launching a trial. Sales wants an email that gets a prospect to try it this afternoon.",
    principle: "Separate the promises in a pitch. Match each to a source and check the unit, audience and conditions. Lead with a detail you can prove.",
    evidence: [
      { label: "Pilot survey", text: "Twenty teams tried the app. Twelve answered the survey. Nine respondents said preparing a first draft felt faster. We collected no time measurements." },
      { label: "Product sheet", text: "Turn project notes into an editable proposal outline. The 14-day trial includes one live group orientation. No card required." },
      { label: "Pricing page", text: "Exporting a proposal requires a paid plan. Plans start at $29 per team per month. Trial users can edit and save outlines inside the app." }
    ],
    draft: "Write proposals 75% faster. Get two weeks of live coaching and export your first proposal free. Start now, no card required.",
    question: "Which line could the sales team defend with the survey alone?",
    options: [
      { text: "Teams cut drafting time by up to 75%.", correct: false, feedback: "The fraction describes respondents. Nobody measured minutes, even for the fastest team." },
      { text: "Three out of four pilot teams said they drafted faster.", correct: false, feedback: "Eight teams never answered. We only know how 12 of the 20 felt." },
      { text: "Nine of 12 survey respondents said the first draft felt faster.", correct: true, feedback: "This preserves the count, audience and perception. You could also lead with a demonstration instead." }
    ],
    artifact: "Trial invitation",
    task: "Write a subject and email. Suggest something to try, explain exports and offer one next step.",
    rubric: [
      "My subject promises something the prospect can actually do.",
      "Any survey claim preserves who answered and what they reported.",
      "I explain trial limits before asking the reader to start."
    ],
    example: "Subject · Turn your project notes into a proposal outline\n\nHave a proposal due this week? Try a sample set of project notes and edit the outline the app creates. You can save it in the app during your 14-day trial and join one live group orientation. Exports require a paid plan, starting at $29 per team per month.\n\nStart your trial today. No credit card required.",
    prompt: "Check each claim in this email against the approved survey, product sheet and pricing page. Quote the supporting words or flag the gap. Then draft a brief invitation using only supported claims. Put paid features beside the trial offer.",
    discussion: "Which phrase in the original pitch would cause the first disappointed customer to contact support?",
    transfer: "Ask a colleague to source every number and every use of “free” in your next campaign."
  },
  {
    id: "people",
    course: "AI203",
    area: "Team onboarding",
    title: "Which instructions should a new hire follow?",
    minutes: 10,
    outcome: "Build a first-day guide from approved material and route unanswered questions to a person.",
    role: "Team supervisor",
    brief: "A new coordinator will prepare the museum’s Friday newsletter. You find three possible sources for an AI-assisted guide.",
    principle: "Before drafting, check each source’s audience, owner and status. Share only authorized material with the assistant. Ask the owner to resolve gaps.",
    evidence: [
      { label: "Communications handbook · current", text: "Approved for staff training in the internal assistant. Draft in the newsletter workspace. Send the preview to the duty editor. Only the duty editor can publish. For coverage questions, contact the communications lead." },
      { label: "Volunteer quick guide · retired", text: "Last season’s instructions said coordinators could schedule the issue themselves if the editor had not replied by Thursday afternoon." },
      { label: "Manager handover · restricted", text: "The folder description mentions staff absences and personal contact details. Managers only. Excluded from assistant use and training materials." }
    ],
    draft: "Send your preview on Thursday. If the editor is away, check the manager handover for a personal number. Schedule the newsletter yourself if you haven’t heard back by 4 p.m.",
    question: "How should you rebuild the guide?",
    options: [
      { text: "Start fresh with just the current handbook and flag the coverage question.", correct: true, feedback: "The handbook names a contact for coverage and reserves publishing for the duty editor." },
      { text: "Include the retired guide for context and keep its deadline unless contradicted.", correct: false, feedback: "A missing deadline doesn’t revive a retired procedure. Confirm timing with the lead." },
      { text: "Ask the assistant to remove names from the handover before drafting.", correct: false, feedback: "Redaction would already expose the file to the assistant. Leave it out entirely." }
    ],
    artifact: "First-day guide",
    task: "Write a checklist for when the editor is unavailable. Cite the source and ask the lead one question.",
    rubric: [
      "I used only the current, approved source.",
      "My checklist distinguishes preparing a preview from publishing.",
      "I named who handles coverage and left unconfirmed timing open."
    ],
    example: "Friday newsletter · Current communications handbook\n1. Prepare your draft in the newsletter workspace.\n2. Send a preview to the duty editor. Only that editor may publish.\n3. If the editor is unavailable, keep the issue in draft and contact the communications lead. Ask “Who is covering this issue, and when do they need the preview?”",
    prompt: "Use only the approved handbook excerpt below to write a first-day checklist. State which role owns each action. List missing deadlines or backup arrangements as questions for the named contact. Do not invent permissions.",
    discussion: "If the retired guide disappeared tomorrow, which parts of the AI draft would still lack support?",
    transfer: "Ask an onboarding folder’s owner to identify current sources and remove retired copies from suggested reading."
  },
  {
    id: "pilot",
    course: "AI301",
    area: "Business integration",
    title: "Is the pilot ready to expand?",
    minutes: 15,
    outcome: "Count review and repair time to decide whether a pilot should expand, change or stop.",
    role: "Operations manager",
    brief: "Your events team tested AI drafts of exhibitor welcome packs for two weeks. Should a second team join?",
    principle: "Compare equal volumes of finished work. Count drafting, checking and repairs. Test each rollout condition separately.",
    evidence: [
      { label: "Manual baseline", text: "The previous 40 comparable packs averaged 12 staff minutes each, including schedule checks." },
      { label: "Pilot log · 40 packs", text: "Each pack took 5 minutes to draft and 2 to review. Ten needed 8 extra minutes each for repairs, including two packs with incorrect setup dates caught before release." },
      { label: "Director’s rollout rules", text: "Expansion requires at least 20% time savings and correct setup dates on 39 of 40 drafts or better before review. Pause if any wrong date reaches an exhibitor. Otherwise revise and retest." }
    ],
    draft: "Drafts took 200 minutes versus 480 manually, a 58% saving. Every exhibitor received the correct date. We’re ready to roll this out across both teams.",
    question: "Which decision follows the director’s rules?",
    options: [
      { text: "Expand with review because the final packs were accurate.", correct: false, feedback: "The accuracy rule measures drafts before review. Corrected packs hide reviewer interventions." },
      { text: "Revise and retest because only 38 drafts had the right date.", correct: true, feedback: "Staff saved 25% after repairs but missed the accuracy target by one. No errors went out." },
      { text: "Pause immediately because two setup dates were wrong.", correct: false, feedback: "Reviewers caught both mistakes. Only a released error requires a pause." }
    ],
    artifact: "Rollout decision",
    task: "Show your arithmetic, name the failed condition and assign one change to test.",
    rubric: [
      "I included review and repairs once each in the time comparison.",
      "I checked original drafts and released packs separately.",
      "My retest has an owner, a specific change and measurable limits."
    ],
    example: "Revise before expanding. Manual work took 40 × 12 = 480 minutes. The pilot took 40 × (5 + 2) + 10 × 8 = 360. We saved 120 minutes, or 25%. Only 38 of 40 drafts had the right date. Both errors were caught.\n\nHave the events lead require a schedule reference beside each date. Keep human review. For the next 40 comparable packs, require at most 384 minutes and at least 39 correct dates before review. Pause if any wrong date goes out.",
    prompt: "Compare staff minutes and percentage saved using these logs. Check each rule at the specified stage. Separate measured results from proposals. Flag missing costs before estimating dollar returns.",
    discussion: "Would one extra minute per pack with unchanged repairs still meet the time target?",
    transfer: "Agree on the baseline, pause rule and decision maker before your next pilot."
  }
];
