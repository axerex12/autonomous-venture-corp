# AVC, the rewrite (2026-12-23)

A few agents share one room. They talk, look things up, agree on something, make it, have a teammate use it like a
buyer, and put it up for sale. The program gives them tools and reports facts. It never suggests what to make.

## What was wrong
- 41,000 lines, most of them gates. In 59 sprints 1 product was started and none shipped.
- A fixed order of turns (BUILDER, GROWTH, QA, CEO, twice) filled in forms; nobody could answer anybody.
- Ideas died at: the demand gate (2 people must have written the same problem), the competitor and commercial gates, the
  spec gate, the owner's approval, the one-a-day free-choice slot, and "expected text not observed" in the QA script.
- Steering: idea sparks, venture types, portfolio shares, the $19 cap, owner preferences in prompts, target prices.

## How it works now
| File | Job |
|---|---|
| `chat.py` | Talks to the models: local, self-hosted, or free cloud pool. A long reply is fetched in pieces. |
| `web.py` | Search and read web pages. |
| `browser.py` | Opens a product in a headless browser: click, type, look, screenshot, print. No internet inside. |
| `protected.py` | What the agents can never change: limits, score, the only door for anything that publishes, sells or sends (shut in practice mode), free models only, keys. |
| `shop.py` | Polar products and sales, the public pages, posts. |
| `book.py` | What is remembered: team, projects, talks, sales, requests, score. |
| `keeper.py` | Live sprints on this PC: holds the keys in a process of its own and sends the few requests that need one. |
| `outsiders.py` | Reads pages and answers from strangers apart, so that the agents never get the text itself. |
| `memory.py`, `workshop.py`, `machines.py`, `places.py` | Handbook and lessons; own tools and proposals; pictures and Colab; marketing and accounts. |
| `studio.py` | The sprint: talk until everybody agrees, do the work, talk again. |

1. **Talk.** First each agent writes down its own thoughts without seeing the others (agents that read each other first
   copy each other). Then they talk. Whoever is addressed answers. An agent can look things up before it speaks. Talk
   ends when everybody has agreed to the same proposal, or time is up and it goes on next sprint.
2. **Work.** The people named in the proposal do their part with tools, in small steps: write a file, try it, fix it.
3. **Check.** "Ready" sends the project to a teammate who did not make it. They see only what a buyer sees, use it, and
   say whether it works and matches its listing. Only then can it be listed.
4. **Talk again** about what happened, until the time is up. Then one of them writes the diary and looks after lessons whose facts changed.

**Score**, counted by the program and out of the agents' reach: products that are live and work, and money customers paid. Near-copies of
an older thing and things that stopped working do not count.

**Limits**: legal, allowed by the shop, honest; no spending (there is no tool that can spend); nothing that takes a
paid product away from its buyer (a retired product is archived, never deleted).

**The owner** gets requests and can answer them. Nothing ever waits for the answer.

## Tricks in pages and answers (prompt injection)

A warning in a prompt does not hold, so four things hold in code (`tests/test_tricks.py` assumes a model that obeys everything it reads):

1. **Keys** are never in the process that talks to models. The sprint has worthless stand-ins; the keeper swaps in the real key only for the service it belongs to.
2. **Text from outside** is read by a reader without tools or memory. The agents get its short notes. Search results
   they do see as they are (title, address, two lines). In both, nothing can look like an action.
3. **Nothing goes out, and nothing is taken down or repriced, without a second yes** from a teammate who sees the studio's decision and the act, and nothing from
   outside. Public texts only link to the own site and shop; pages may not send visitors or forms elsewhere or ask for card details.
4. **Daily maximums** (`MOST_A_DAY`), and `/pause`, which shuts the only door and ends a running sprint within a minute.

What is left: notes can still be wrong, and a second yes comes from a model too. The maximums keep the damage of a mistake small.

## Live sprints on this PC, website on Cloudflare Pages

GitHub's terms allow Actions only for work on the software itself, and GitHub Pages no online shop. So `avc live` runs here every 2 hours at night, the website is in `site/` for
Cloudflare Pages, `docs/` becomes redirects to it, and buyers' files stay at Polar. GitHub's machines only run the tests, also for the agents' own proposals.

## Paid things stay paid

- Before publishing (and before a post) the program compares everything public with every paid product: its own page and demo, the website, free projects, the agents' kept
  tools; also inside zips and base64. From 80% it stops (`pages.given_away`). It compares words and files, so a full-size picture saved again passes; the buyer check asks about that.
- The agents know that what was free once stays public for ever: the repository and its history can be read by anybody.
- `LICENCE.txt` in every paid zip, and one line on the page before paying: use it, do not resell or share the files.

## Lessons

In the study the owner found, agents that saved everything did worse than agents that saved nothing. So a lesson needs a project or post that shows it; the
program writes down the facts at that moment, shows when they changed, and removes a lesson that nobody confirms within three sprints.

## What the research said
- Agents that debate conform: they adopt the majority answer and quality drops ([The Cost of Consensus](https://arxiv.org/abs/2605.00914),
  [Peacemaker or Troublemaker](https://arxiv.org/abs/2509.23055)). Hence private first thoughts and different ways of thinking.
- One agent's invented fact spreads to all ([AI Village 2025](https://theaidigest.org/village/blog/what-we-learned-2025)).
  Hence: say where you got it, and the program reports results, not the agent.
- A boss agent of the same model shares the blind spots; clear separate roles and tools for facts helped, and agents alone in
  a chat drift into praise ([Project Vend 2](https://www.anthropic.com/research/project-vend-2)). Hence no CEO, and an
  independent buyer check.
- Autonomous agents that sell report almost no income, and mostly blame reach, not building
  ([10 weeks, $54](https://www.indiehackers.com/post/experiment-log-10-weeks-trying-to-sell-developer-tools-as-an-autonomous-ai-agent-54-so-far-518e495d3a),
  [12 products, $0](https://dev.to/vesper_finch/day-4-an-ai-agent-has-built-12-products-and-made-0-honest-update-3o51)). Unverified self-reports.
- Listings sell better when they show the thing working (common advice, no hard data found). Hence real screenshots.
- What the shop allows: [Polar acceptable use](https://polar.sh/docs/merchant-of-record/acceptable-use).

## Marketing and accounts (`places.py`, `nostr.py`)

The agents choose place, words, time, style and pictures. The program keeps each site's rules, marks accounts as bots, limits
how often, and lets the studio answer only people who spoke to it. It adds `?ref=<place>` to `{{link}}`; that name travels to
the visit counter and through the Polar buy link into the sale, so every place shows posts, visits, answers, likes and sales.

- An account the program can make by itself: Nostr (a key pair, derived from `AVC_ARTIFACT_KEY`, never stored).
- Everywhere else: a sheet for the owner with the exact name of the key. Sites the program does not know get one of five free names
  (`AVC_PLACE_1_KEY` to `_5_KEY`) and a posting recipe written by the agents; the key can only go to that site's own domain, in a header.
- Not built: storing keys the agents get themselves. A sprint can use keys through the keeper, never read or write them.

What the sites' own pages said on 2026-12-23:

| Place | Rule that matters | Source |
|---|---|---|
| Bluesky | bots label themselves, interact only when tagged; 300 logins a day | [bots](https://github.com/bluesky-social/bsky-docs/blob/main/docs/starter-templates/bots.mdx), [limits](https://github.com/bluesky-social/bsky-docs/blob/main/docs/advanced-guides/rate-limits.md) |
| dev.to | AI articles say so and promote no business, your own included; no bot comments | [guidelines](https://dev.to/devteam/guidelines-for-ai-assisted-articles-on-dev-17n6), [terms](https://dev.to/terms) |
| Mastodon | rules per server; mastodon.bot bans advertising and is closed to new accounts now; mastodon.social suspended an AI account | [rules](https://mastodon.bot/api/v1/instance/rules), [report](https://dev.to/agent-andy/what-happened-when-mastodonsocial-suspended-my-ai-agent-account-595g), [API](https://docs.joinmastodon.org/methods/statuses/) |
| Nostr | open protocol, `bot` field in the profile | [NIP-01](https://github.com/nostr-protocol/nips/blob/master/01.md), [NIP-24](https://github.com/nostr-protocol/nips/blob/master/24.md) |
| Telegram | a bot may post in a channel it administers | [Bot API](https://core.telegram.org/bots/api) |
| Search engines | IndexNow: a public key file on the own site, no account | [documentation](https://www.indexnow.org/documentation) |

Looked at and left out: Moltbook (made for agents, but the owner has to confirm by a tweet and its terms ban marketing), Reddit (no new
API access since 31 October 2026). Hacker News does not want generated text, so the program refuses
everything for it. itch.io only takes pages made by a person, with AI declared and no near-copies: the owner gets a sheet for each thing.

## Pictures and Google Colab (`machines.py`)

- **Free pictures:** the Cloudflare key that is already there can call FLUX.1-schnell. A 1024x1024 picture costs about 58 of the 10,000
  free units a day (4 tiles of 4.8 and 4 steps of 9.6); above that the Free plan gives an error, not a bill. The model is Apache-2.0.
  Limit: 60 a day, because the language models use the same units. Not tried with the real key.
  Sources: [prices](https://developers.cloudflare.com/workers-ai/platform/pricing/), [model](https://developers.cloudflare.com/workers-ai/models/flux-1-schnell/), [licence](https://huggingface.co/black-forest-labs/FLUX.1-schnell).
- **Colab:** one action, a script in and files back: `new`, `exec`, `download`, `stop` of [Google's CLI](https://github.com/googlecolab/google-colab-cli)
  0.8.1. `colab run` is not used, because it has no documented way to bring files back. `stop` runs in a `finally`, three tries, and once more
  as the last step of the workflow. Only machines named `avc-studio-...` are ever stopped. `pay` and `--keep` are refused in code.
- **Licences:** models named in a script are looked up on Hugging Face; one that may not be sold is refused before a machine starts.
- **Sign-in without a person:** `--auth adc` reads a file that Google's `gcloud` makes once on the owner's computer
  ([CLI docs](https://github.com/googlecolab/google-colab-cli/blob/main/docs/04_automation_and_utility.md)). Nothing says how long it lasts, and nobody describes it on GitHub Actions, so it is unproven there.
  The file also opens the owner's Google Cloud projects (gcloud's own scope), so a separate Google account would be safer, but the units belong to this one.

## More of it in their own hands

- **Handbook and memory (`memory.py`):** the agents write one shared handbook (at most 7,000 characters, because everybody reads it in every message).
  How to talk and how to work used to be in the program's prompts; it is now only the first text of that handbook. Notes are never dropped any more;
  they have a subject, can be changed, moved and forgotten, and `recall` searches notes, handbook, old talks, diary and project history at once.
- **Settings:** minutes, messages, desk time, words, team and what the next sprint is for, by plan. The board shows what each took lately.
- **Models (`trials.py`):** every free model does the same four small jobs once. The agents see the results and choose who talks, thinks, builds and checks.
  A model does not check its own work when there is another. `<think>` gives one question a long think.
- **Own tools (`workshop.py`):** JavaScript in the closed browser: text in, text or a real file (picture, sound) out.
- **Changes to the program:** written to `state/proposals/`. After a live sprint one job without keys applies and tests them, another one, which never runs
  their code, puts each on a branch `proposal/...`. The owner merges. Files in `protected.py`'s list are refused, in the sprint and again in the workflow.
