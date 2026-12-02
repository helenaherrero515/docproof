"""Model triage through SIE.

Classify (GLiClass) sorts a failure into one of six classes with a score. A top score
under 0.6 gets a Decide second opinion: 0.8 or more goes to repair, 0.4 to 0.8 goes to
the human queue, under 0.4 is not a doc bug (FR-5)."""
