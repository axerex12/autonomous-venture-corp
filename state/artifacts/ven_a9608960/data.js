const defaultTemplates = {
  'Basic': 'Act as an expert assistant. Context: {{source}}. Task: {{task}}.',
  'Summary': 'Summarize the following text in 3 bullet points: {{source}}',
  'Code Review': 'Review this code for bugs and security risks: {{source}}',
  'Brainstorm': 'Give me 5 creative ideas based on: {{source}}',
  'Rewrite': 'Rewrite the following in a {{tone}} tone: {{source}}',
  'Q&A': 'Generate 3 challenging questions based on: {{source}}',
  'Explain Like I am 5': 'Explain this content to a 5-year-old: {{source}}',
  'Translate': 'Translate the following into {{language}}: {{source}}'
};
export default defaultTemplates;