/* Optional workshop material is loaded separately from verified course editions.
   One approved language file per visit, with no third-party translation requests. */
(() => {
  'use strict';
  const names = {
    en:'English', es:'Español', fr:'Français', 'pt-BR':'Português (Brasil)',
    'zh-Hans':'简体中文', 'zh-Hant':'繁體中文', ja:'日本語', ko:'한국어',
    hi:'हिन्दी', id:'Bahasa Indonesia', ar:'العربية'
  };
  const english = {
    "header": {
      "skip": "Skip to workshop",
      "center": "Learning Center",
      "book": "Book a workshop",
      "explore": "Explore individual courses",
      "language": "Language",
      "free": "Free workshop",
      "min": "min",
      "noLogin": "No sign-in",
      "title": "Business AI in practice",
      "open": "Open workshop",
      "plan": "Build a pilot plan",
      "modules": "Workshop modules",
      "tryCase": "Try a business case",
      "blurb": "Work through four decisions with fictional company records. Challenge an AI draft, write your recommendation and compare it with a worked example."
    },
    "home": {
      "lead": "A sales pitch sounds convincing. A pilot looks profitable. What would you check before you act?",
      "first": "Start the first case",
      "meetings": "For team meetings",
      "leadTeam": "Lead a live discussion",
      "instruct": "Choose one case and print a worksheet for each person. Select “Present to a team” to show the evidence and take a vote before revealing the answer.",
      "noAccount": "No account or AI subscription needed. The cases use fictional records.",
      "pack": "Print participant worksheets",
      "choose": "Choose a case",
      "reviewed": "{0} of {1} reviewed on this page",
      "revisit": "Revisit case",
      "resume": "Resume case",
      "begin": "Start case",
      "apply": "Apply it at work",
      "design": "Design a two-week pilot",
      "rules": "Set the review rules and account for corrections before promising a time saving.",
      "temporary": "This workshop is ungraded. Drafts and checkmarks last until you reload or leave this page. Print any work you want to keep."
    },
    "steps": {
      "read": "Read",
      "decide": "Decide",
      "write": "Write",
      "review": "Review",
      "steps": "Practice steps",
      "all": "All cases",
      "caseNo": "Case {0}",
      "sheet": "Print worksheet",
      "present": "Present to a team",
      "file": "Fictional case file",
      "source": "Source records",
      "draft": "AI draft · Check before using",
      "role": "Your role",
      "decision": "The decision",
      "how": "How to approach it",
      "make": "Make your decision",
      "check": "Check decision",
      "respond": "Write your response",
      "right": "Supported by the records",
      "again": "Look again",
      "retry": "Try another option.",
      "chooseOne": "Choose an option first."
    },
    "write": {
      "deliver": "Your deliverable",
      "placeholder": "Use the fictional case records…",
      "privacy": "Use fictional details only. Your draft stays on this page. Print a copy before leaving.",
      "answer": "One way to answer",
      "selfCheck": "Check your own response",
      "revise": "Revise your draft above as needed. Check each point once you can show it in your work.",
      "finish": "Finish review",
      "print": "Print my work",
      "done": "Review complete · Ungraded",
      "transfer": "Take it to work",
      "prompt": "A prompt to adapt",
      "safety": "Use an approved tool and material you have permission to share. Check the result against the source.",
      "tryPrompt": "Try this prompt with the case records",
      "useTool": "Copy this exercise into an approved tool. Which parts of its answer would you keep?",
      "exerciseText": "Practice prompt and fictional sources",
      "select": "Select exercise text",
      "nextCase": "Next case",
      "related": "Related course",
      "include": "What to include",
      "compare": "Compare with an example",
      "firstWrite": "Write your response before continuing.",
      "incomplete": "Check each point against your work before finishing.",
      "draftLabel": "Draft to check",
      "fictional": "Fictional records",
      "selfReview": "Self-review",
      "discuss": "Discuss",
      "tryWork": "Try it at work",
      "ungraded": "Ungraded practice"
    },
    "slide": {
      "brief": "Brief",
      "evidence": "Evidence",
      "vote": "Vote",
      "debrief": "Debrief",
      "writeSlide": "Write",
      "compareSlide": "Compare",
      "discussSlide": "Discuss",
      "cue": "Your role is {0}. What would you need to know?",
      "records": "What do the records show?",
      "exit": "Exit presentation",
      "count": "{0} of {1}",
      "back": "Back",
      "keys": "Use the arrow keys to move · Esc to exit",
      "end": "End presentation",
      "reveal": "Reveal reasoning",
      "next": "Next",
      "implement": "Business AI · Implementation"
    },
    "lesson": {
      "more": "Try a second case",
      "optional": "Optional · 2 minutes",
      "compareReason": "Compare your reasoning",
      "team": "Discuss with your team",
      "workshop": "Business AI workshop",
      "practiceNote": "Take a second look at an AI draft, write your own response and compare it with a worked example. This is ungraded practice.",
      "relatedTab": "Open a related case in a new tab",
      "bring": "Bring a case to your team",
      "dashboard": "Work through four business decisions with a printable worksheet and a presentation mode. Free practice, separate from your course record.",
      "applied": "In practice",
      "AI101": "Write a reusable prompt for a project brief with missing details.",
      "RAI101": "Decide which parts of a customer request need human judgment.",
      "AI201": "Turn a sales conversation into a clear handoff with owners and deadlines.",
      "AI202": "Compare research and defend a recommendation to a manager.",
      "AI203": "Spot a risky instruction before it reaches a shared account.",
      "AI301": "Design an AI pilot with a review step and a rule for stopping."
    },
    "plan": {
      "task": "One task and output",
      "owner": "Decision owner and dates",
      "source": "Allowed sources and limits",
      "reviewer": "Who checks and releases?",
      "quality": "First-pass quality test",
      "stop": "Stop rule and fallback",
      "change": "One change to test next",
      "count": "Items in each group",
      "manual": "Manual min / item",
      "draft": "AI draft min / item",
      "check": "Review min / item",
      "repairs": "Items repaired",
      "fix": "Extra min / repair",
      "target": "Time savings goal (%)",
      "required": "Passes required",
      "passed": "First-pass successes",
      "stopped": "Did the stop rule trigger?"
    },
    "hint": {
      "task": "Draft one section of a new client brief.",
      "owner": "Account lead, two weeks starting May 3.",
      "source": "Approved templates only. Exclude client details.",
      "reviewer": "A coordinator checks each draft before sharing.",
      "quality": "Does each draft use the current service terms?",
      "stop": "If old terms go out, pause and return to manual review.",
      "change": "Add the source date to each draft and rerun the same test."
    },
    "sample": {
      "task": "Draft exhibitor welcome packs for one events team.",
      "owner": "Events director · Two-week pilot, decision at the end of week two.",
      "source": "Use the approved event schedule. Exclude exhibitor contact information.",
      "reviewer": "The events lead checks the schedule and signs off before release.",
      "quality": "Each draft must give the correct setup date before review.",
      "stop": "If a wrong date reaches an exhibitor, pause and prepare packs manually.",
      "change": "Require a schedule reference beside each date. Repeat the test on 40 comparable packs."
    },
    "math": {
      "whole": "{0} needs a whole number from {1} to {2}.",
      "range": "{0} needs a number from {1} to {2} with up to two decimals.",
      "max": "{0} cannot exceed the {1} items in the group.",
      "targets": "Set your targets",
      "input": "Compare two groups of equal size. Fill in the times, quality counts and stop check to see the result.",
      "invalid": "Check your figures",
      "under": "under 0.01",
      "same": "No time saved",
      "saved": "{0} min saved ({1}%)",
      "added": "{0} min added ({1}%)",
      "manual": "Manual",
      "assisted": "Assisted",
      "ready": "Ready for manager review",
      "revise": "Revise and retest",
      "left": "{0} min left in the {1} min budget.",
      "cut": "Cut {0} min to reach the {1} min budget.",
      "passed": "{0} of {1} passed before review.",
      "met": "Quality target met.",
      "need": "You need {0} more to meet the target.",
      "review": "Account for review",
      "allow": "Budget time for a human check before considering expansion.",
      "risk": "Check quality and risk",
      "missing": "Enter both targets, the number passing before review and whether the stop rule triggered.",
      "pause": "Pause the pilot",
      "fallback": "Use your fallback and flag the issue to the decision owner before restarting."
    },
    "tool": {
      "sheets": "Pilot worksheets",
      "example": "Worked example",
      "own": "Your plan",
      "reset": "Reset example",
      "print": "Print or save PDF",
      "help": "Use roles and invented details. Keep private data out. Entries stay on this page until you reload or leave. Print to keep a copy.",
      "define": "Define a small trial",
      "effort": "Count the full effort",
      "equal": "Use equal groups of similar items. Include the usual checks in manual time. Count extra fixes separately, once per repaired item.",
      "criteria": "Set the decision rules",
      "agree": "Agree on both targets before the trial. Count correct first drafts before a reviewer fixes anything.",
      "choose": "Choose an answer",
      "no": "No",
      "yes": "Yes",
      "costs": "These figures cover staff time per batch. Weigh setup, training, tool costs and risks separately before the owner decides.",
      "name": "Business AI",
      "time": "Time per batch",
      "rules": "Decision rules",
      "signoff": "Owner’s decision and review date",
      "caution": "Consider setup, training, tool costs and risk separately. Any expansion requires the owner’s decision.",
      "event": "AI pilot plan · Events example",
      "title": "AI pilot plan",
      "challenge": "Try adding one minute to each review. How much would the events team need to save elsewhere?",
      "reversible": "Choose a reversible task. Describe the output, who can approve it and what would send the team back to its usual process."
    }
  };
  const available = new Map([['en', {ui:english}]]);
  const pending = new Map();
  function register(id, pack) {
    if (Object.hasOwn(names,id) && id !== 'en' && pack.ui && pack.practice && pack.cases) {
      available.set(id,pack);
    }
  }
  function load(id) {
    if (!Object.hasOwn(names,id)) return Promise.resolve(null);
    if (available.has(id)) return Promise.resolve(available.get(id));
    if (!pending.has(id)) {
      const request = new Promise(resolve => {
        const script = document.createElement('script');
        const finish = () => {
          clearTimeout(timer);
          pending.delete(id);
          resolve(available.get(id) || null);
        };
        // A failed or slow optional bundle must never lock a learner out.
        const timer = setTimeout(finish, 5500);
        script.src = '/static/atlas_courses/locales/' + id + '.js?v=1';
        script.onload = script.onerror = finish;
        document.head.append(script);
      });
      pending.set(id,request);
    }
    return pending.get(id);
  }
  const format = (text, ...args) => text.replace(/\{(\d+)\}/g, (_,i) => String(args[i]));
  const escape = text => String(text).replace(/[&<>"']/g, c =>
    ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
  function labels(ui, ...groups) {
    return Object.fromEntries(groups.flatMap(name =>
      Object.entries(ui[name]).map(([k,v]) => [k,escape(v)])));
  }
  const practice = id => id === 'en' ? window.ATLAS_PRACTICE : available.get(id)?.practice;
  const ui = id => available.get(id)?.ui;
  window.AtlasLanguage = {names,register,load,format,escape,labels,practice,ui};
})();
