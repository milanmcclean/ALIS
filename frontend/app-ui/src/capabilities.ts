// Per-capability suggested starter prompts. Clicking a card selects the
// capability and prefills the composer with a runnable example the user can
// send as-is or edit. Keyed by mode id; modes without a suggestion just focus
// the empty composer.
export const SUGGESTIONS: Record<string, string> = {
  general_assist: 'Summarize what the corpus says about retention requirements.',
  knowledge_qa: 'What does the corpus say about revision control? Cite the sources.',
  research: 'Compare how past projects in the archive handled the same requirement.',
  // these start from their own controls: a checklist picker, or an attached document
  checklist_draft: '',
  document_read: '',
  rendering_refinement: '',
}
