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
| `outside.py` | The only door for anything that publishes, sells or sends. In practice mode it is shut. |
| `shop.py` | Polar products and sales, the public pages, posts. |
| `book.py` | What is remembered: team, projects, talks, sales, requests, score. |
| `studio.py` | The sprint: talk until everybody agrees, do the work, talk again. |

1. **Talk.** First each agent writes down its own thoughts without seeing the others (agents that read each other first
   copy each other). Then they talk. Whoever is addressed answers. An agent can look things up before it speaks. Talk
   ends when everybody has agreed to the same proposal, or time is up and it goes on next sprint.
2. **Work.** The people named in the proposal do their part with tools, in small steps: write a file, try it, fix it.
3. **Check.** "Ready" sends the project to a teammate who did not make it. They see only what a buyer sees, use it, and
   say whether it works and matches its listing. Only then can it be listed.
4. **Talk again** about what happened, until the time is up. Then each agent writes what it wants to remember.

**Score**, counted by the program and out of the agents' reach: products that are live and work, and money customers paid.

**Limits**: legal, allowed by the shop, honest; no spending (there is no tool that can spend); nothing that takes a
paid product away from its buyer (a retired product is archived, never deleted).

**The owner** gets requests and can answer them. Nothing ever waits for the answer.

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
