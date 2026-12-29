# Project Brief Generator — Spec

## What it does
Single HTML file. User fills a form with project details, clicks "Generate PDF", browser's native `window.print()` produces a clean formatted PDF they can save or share. No external dependencies. Print stylesheet hides the form and shows only the formatted brief.

## Fields (in order)

### Required
1. **Client Name** — single-line text input. Placeholder: "Acme Corp"
2. **Project Title** — single-line text input. Placeholder: "Website Redesign"
3. **Scope Summary** — textarea, 4 rows. Placeholder: "Brief description of what the project covers"

### Optional (skip section in output if empty)
4. **Deliverables** — textarea, 6 rows. One item per line. Placeholder: "Homepage design\nMobile responsive layout\nCMS integration"
5. **Timeline / Deadline** — date input (`type="date"`). Label: "Target completion date"
6. **Budget Range** — single-line text input. Placeholder: "$5,000–$8,000"
7. **Additional Notes** — textarea, 4 rows. Placeholder: "Any other context, preferences, or constraints"

## Form Layout (screen view)
- Clean, minimal styling. System font stack (`-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif`).
- Max-width container, centered, comfortable padding (24px sides).
- Each field: label above input, 16px gap between fields.
- Labels are bold, 14px. Inputs have light border (#ccc), 8px border-radius, full width of container, 10px padding.
- "Generate PDF" button at bottom: solid dark background (#222), white text, 12px 32px padding, 6px border-radius, cursor pointer. On hover slightly lighter (#444).
- A small footer line: "Made by Plainkit — AI-built tools. No data leaves your browser."

## Output Layout (print view)
When `window.print()` fires, the print stylesheet activates:

### Hidden in print
- The form container (`#form`) is `display: none`.
- The brief preview (`#brief`) becomes visible and fills the page.

### Brief structure (top to bottom)
1. **Header**: "Project Brief" as `<h1>`, 28px, bold. Below it a thin horizontal rule.
2. **Client Name** — label "Prepared for:" in small caps gray (#666), then the client name in 18px bold below.
3. **Project Title** — label "Project:" in small caps gray, then title in 18px bold.
4. **Scope Summary** — section heading "Scope" (16px, uppercase, letter-spacing 1px, #333), then the scope text in 14px, line-height 1.6.
5. **Deliverables** *(only if non-empty)* — section heading "Deliverables", then each line rendered as a `<li>` in an unordered list. 14px, line-height 1.8.
6. **Timeline / Deadline** *(only if non-empty)* — label "Target date:" small caps gray, then the formatted date (e.g., "January 15, 2027") in 14px.
7. **Budget Range** *(only if non-empty)* — label "Budget:" small caps gray, then the budget text in 14px.
8. **Additional Notes** *(only if non-empty)* — section heading "Notes", then text in 14px, line-height 1.6.

### Print CSS rules
```css
@media print {
  #form { display: none; }
  #brief { display: block; }
  body { margin: 0.5in; font-family: Georgia, 'Times New Roman', serif; color: #111; }
  h1 { font-size: 28px; margin-bottom: 4px; border-bottom: 1px solid #ccc; padding-bottom: 8px; }
  /* section headings, labels, list styles as described above */
}
```

- Use a serif font (Georgia) in print for professionalism. Sans-serif on screen is fine.
- Page margins: 0.5in all sides via `@page { margin: 0.5in; }`.
- No page-break-inside on sections unless content is very long — let it flow naturally.

## Behavior & Edge Cases
1. **Empty required fields**: If Client Name, Project Title, or Scope Summary are empty when Generate is clicked, show a simple alert: "Please fill in the required fields (Client Name, Project Title, Scope Summary)." Do not trigger print.
2. **Empty optional fields**: Those sections simply do not appear in the brief output. No blank headings.
3. **Special characters** (`&`, `<`, `>`, `"`): Must be properly escaped when injected into the brief DOM. Use `textContent` or a safe escape function — never innerHTML with raw user input.
4. **Very long text**: Scope and Notes can be any length. The print layout should flow to multiple pages naturally. No truncation.
5. **Deliverables parsing**: Split on newlines (`\n`). Trim each line. Filter out empty lines. Render as bullet list items.
6. **Date formatting**: Convert `YYYY-MM-DD` from the date input to a human-readable format like "January 15, 2027" using basic JS (no library). Handle invalid/empty gracefully.
7. **Mobile viewport**: Form must be usable on screens as narrow as 360px. Inputs full width, button full width or comfortably tappable (min 44px height). The print output is for PDF so mobile print layout matters less, but the form experience does.
8. **iOS Safari print**: `window.print()` works on iOS 13+. If it fails silently, we add jsPDF as fallback — but try native first per team agreement.

## Technical Notes for Tove
- Single file: `product/index.html`. All CSS inline in `<style>`, all JS inline in `<script>`.
- Two main divs: `#form` (the input form) and `#brief` (the printable output, hidden by default on screen via `display:none`).
- On "Generate": validate required fields → populate `#brief` DOM safely → call `window.print()`.
- The brief should also be visible on screen after generation if user wants to review before printing — show it below the form with a "Back to editing" link, or just let the print dialog handle it. Your call, but test what feels right.
- No external resources whatsoever. No CDN, no fonts loaded from Google, nothing.

## Listing Text (for publishing)
**Title:** Project Brief Generator  
**Price:** $3  
**Description:** Fill in your client details, project scope, deliverables, timeline, and budget — get a clean, professionally formatted PDF brief you can send immediately. No signup, no data collected, everything runs in your browser. Perfect for freelancers and agencies who need to look sharp without spending an hour on formatting.
