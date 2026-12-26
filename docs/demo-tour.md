# Demo tour

Guided tours of every feature in **demo mode** (fake INSA-like data in `data/demo.db`; nothing is sent or written). Switch to demo in the sidebar (or *More* on the phone). These were written phase by phase while the app was built; the main [guide](guide.md) describes the features by what they do.

## The basics (15 minutes)

**On the Mac (demo mode):**
1. **Today**: next block + tiny step + **▶ Start now**, if-then plans, quick capture, timeline.
2. **Week → Next week → Generate proposal**. Dashed blocks are proposals. *Accept* /
   *Move* / *Drop*, then **Approve week**, then **Export .ics**.
3. **Night check-in**: tap 🟡 Half on a block. The "how much is left" choices appear.
   **Save** takes you straight to the **re-plan diff**. Approve it.
4. **Settings → Notifications**: **Send test message** and **Run the background check now**.
   Nothing is sent: in dry-run the messages appear in the **outbox** below, each ending with
   the link to its page. Click a nudge's link and you land on the block with its Start button.
5. Make the window narrow (or open it on your phone, step 4 below): bottom tab bar,
   stacked tables, no sideways scrolling.

**On the iPhone** (after docs/guide.md §5, On your phone): open the address it gives in Safari →
Share → **Add to Home Screen**. It opens full-screen like an app. On the Mac (Chrome/Edge):
the install icon in the address bar.

---

## Starting aids, rules, history, Apple (15 minutes)

1. **Today → a block → ✅ Started**: the focus timer runs (pause / resume). The check-in
   pre-fills the minutes. Try **⏰ 10 min** (one last ping in 10 min) and **❌ Not today** (asks why).
2. **Today → ⚡ I'm motivated NOW**: pick 25/45/60 min, it proposes the best task that really
   fits, **Start** creates the block right now.
3. **Today → 🫠 I'm overwhelmed**: keeps the 2 most important blocks of today, shows where the
   rest goes (tomorrow or later), nothing changes until you approve.
4. **Week → Next week**: the DS Maths is ≤ 5 days after the weekend → **🔥 exam crunch** banner
   (revision first, backlog slots and low-priority courses paused). Look for **Gym — Push/Pull/Legs**,
   the Saturday **mixed problems** session, 📍 **on campus** blocks in gaps / at the library.
   Switch **Week type** to *Exam week* or *Holiday week* and regenerate.
5. **Night check-in**: 🔋 *Low-energy* (= Half), revision blocks ask **how well you know the topic (1–5)**,
   skipping a 🪨 big rock asks for a reason.
6. **Week → 🕓 History**: plan vs reality, **↩ Restore** an earlier version (every approval and
   re-plan is saved; a restore can itself be undone).
7. **📊 Dashboard**: start latency (main metric, going down in the demo), start rate, carry-overs,
   gym, best start hours, revision coverage, habits (never miss twice), courses, debt, screen time.
8. **🍎 More → Apple** (demo uses a *fake* Apple store): **Sync now** writes the plan, 3 of
   "your" reminders appear in the **Inbox** (→ Make task), **✔ Tick on phone** marks the block
   ✅ Done, **↩ Undo last sync** reverts it.
9. **Courses**: *CS50x* is **queued** (starts after Probabilités; max 2 active), the workshop has
   prep + follow-up blocks, "real speed ×1.12" corrects the finish date.

## The secretary (10 minutes)

1. **📥 Inbox** (tab bar): two school emails (the promo email from a non-school sender is not
   even stored). **→ Task** turns the scholarship form into a task with its deadline. The
   *interrogation écrite* email mentions an exam that isn't in ADE: **+ Add exam**.
   Above: a **timetable change** (room changed). After **Apple → Sync now**, your own reminders
   show up here with a category, a *duplicate* flag, and **Today / Tomorrow / This week** when they have no date.
2. **More → 🤵 Secretary**: "Moodle: TP 3 … due" was added **automatically** (level 1) → **↩ Undo**.
   Set **autonomy 0** and everything becomes a proposal you approve in the Inbox.
3. **Week → 💡 Why this plan?** (true facts computed by Python), then **✏️ Change in words**:
   `move gym to Thursday 18:00`, `déplace révision à vendredi 17h`, `drop DM`, `shorten DM to 30 min`
   → you see the change → **✔ Do it**. Python checks the slot (classes, sleep, overlaps).
4. **More → 🎯 Goals**: "Projet Info — 6 h this month" (#projet). Its tasks get a small boost
   while this week's share isn't done. Write `#projet` in quick capture to tag a task.
5. **A task → 💡 Suggest** a tiny step. **Courses → Paste syllabus** turns a table of contents into modules.
6. **Settings → Notifications → outbox**: the morning brief (auto time: 45 min before your first
   class), the afternoon check (16:45) and ADE alerts, each ≤ 12 lines with a "more" link
   (`/brief/morning`, `/brief/afternoon`).

## Extras (10 minutes)

Everything is under **More → 🧰 Extras** (also in the sidebar).

1. **🔮 What-if**: pick *Next week*, type `CS50` + `600` minutes and `1` extra gym → **Simulate**.
   You see the load before/after and which tasks no longer fit. Nothing is saved.
2. **🧮 Grades**: the demo has Physique 8.5/20 (weak → its tasks get ×1.25) and Maths 14/20 coef 3.
   Add a mark, then **Week → Regenerate**: weak subjects move up a little.
3. **📨 Applications & waiting**: "Airbus — Stage découverte" made an **Apply** task (see Tasks).
   Set it to *Applied* → the task closes. "Scolarité" has not replied for 6 days → 🔔, and the
   morning brief (`/brief/morning`) says "follow up?".
4. **📥 Inbox → ✍️ Reply draft** on a school email: a draft + **Open in Mail** (the app never sends) +
   **Track "waiting for reply"**.
5. **💬 Coach**: ask `why do I skip physique?`: the answer uses your check-ins (with an LLM it is
   rephrased, and any number not in your data is rejected).
6. **A gym block** (Today → tap it): "🎧 Unlocked: Next podcast episode" (temptation bundle). Set a
   **body double** link on Extras: it shows on hard blocks and in their nudges.
7. **Today**: "🎮 leisure earned" after you press ✅ Started on a block, and "🚋 ride home: Flashcards"
   after the last class.
8. **Extras settings**: travel days (light plan, no gym), leave-by places (`Gymnase = 10` → "🚶 Leave
   by 13:45" in the outbox), Codeforces handle / GitHub repos, the Sunday accountability message.
9. **Secretary → autonomy 2**: tick "A GitHub commit / Codeforces submission marks that block done".
   Without the tick, those are proposals you approve; either way **↩ Undo** works.
10. **Week → 🖨️ Print**: one landscape page; use the browser's *Print → Save as PDF*.

Optional `.env` for real use: `BUDDY_ICS_URL` (a classmate's ADE link → **🤝 Study buddy**),
`DISCORD_WEBHOOK_URL` (accountability), `PLANNNER_HOOK_TOKEN` (iOS Shortcut *Arrive home* →
`POST /hook/home?token=…` → the tiny step of your next block). Codeforces and GitHub use their free
public APIs (public repos only).

## CP-SAT, learned energy, Anki, Hevy (5 minutes)

1. **Settings → Plan → Solver: CP-SAT**, then **Week → Next week → Regenerate**. It takes about 1–5 s
   instead of instantly. It starts from the greedy plan and only keeps its own if it places at least as
   many minutes; then it avoids blocks starting after **21:30** (changeable), two heavy blocks
   (homework / revision) in the same free stretch, and the same task twice in a day. Exact-time backlog
   slots stay where you put them. Without OR-Tools (`pip install ortools`), greedy is used.
2. **Settings → Energy → "Learned from your start rate"**: after a few weeks of check-ins, a window where
   you start ≥ 75% of blocks is suggested as *high*, < 45% as *low*. **Apply** one at a time.
3. **Extras → settings**: **🗂 Anki** (needs the free AnkiConnect add-on and Anki open on this Mac):
   ≥ 50 cards due → an "Anki reviews" task for tonight (Secretary → ↩ Undo). **🏋️ Hevy** (needs
   `HEVY_API_KEY`, a Hevy Pro feature): a logged workout proposes "gym done", like GitHub commits.

Google Calendar two-way sync was skipped on purpose: personal calendars already come in through their
private iCal links, and approved blocks go to Apple Calendar (add your Google account to Apple
Calendar to see them in Google too).
