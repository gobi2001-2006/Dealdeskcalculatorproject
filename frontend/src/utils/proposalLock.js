/**
 * Only a draft can be edited (the backend refuses the rest). Accepts a proposal or version status;
 * no status means a proposal that is not saved yet.
 */
export function isProposalLocked(status) {
  return Boolean(status) && String(status).toLowerCase() !== 'draft'
}

export const PROPOSAL_LOCKED_MESSAGE =
  'Only a draft can be changed. A submitted proposal can be recalled, and a returned one reopened, on Review & Submit.'
