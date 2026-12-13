/**
 * Statutory reference table.
 *
 * Mirrors Annexure 1 (Specified Dark Patterns), items 1–8, of the
 * "Guidelines for Prevention and Regulation of Dark Patterns, 2023" notified by the
 * Central Consumer Protection Authority (CCPA) on 30 November 2023 under Section 18 of the
 * Consumer Protection Act, 2019 — plus Section 6(4) of the Digital Personal Data Protection Act, 2023.
 *
 * Annexure 1 lists 13 specified patterns; this workbench analyses the first 8.
 */

export type CcpaClauseNumber = 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8;

export type ClauseId = 'CCPA-1' | 'CCPA-2' | 'CCPA-3' | 'CCPA-4' | 'CCPA-5' | 'CCPA-6' | 'CCPA-7' | 'CCPA-8' | 'DPDP-6-4';

export interface StatutoryClause {
  id: ClauseId;
  /** Short machine code, rendered in JetBrains Mono. */
  code: string;
  /** Annexure 1 item number (CCPA only). */
  clauseNumber: CcpaClauseNumber | null;
  name: string;
  /** Hindi name used in the consumer summary. */
  nameHi: string;
  /** Full citation header used on violation cards and in the dossier. */
  citation: string;
  /** Compact citation for chips/pills. */
  shortCitation: string;
  instrument: string;
  /** Definition as framed in the instrument (paraphrased closely; consult the Gazette text for filings). */
  definition: string;
  /** Recognised sub-forms of the pattern. */
  forms: string[];
  /** Carve-outs stated in the instrument, if any. */
  exceptions: string[];
  /** One-line consumer-facing explanation. */
  plainEnglish: string;
  /** Typical UI evidence the detector looks for. */
  uiSignals: string[];
}

export const CCPA_INSTRUMENT = 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 (CCPA)';
export const CCPA_NOTIFICATION = 'Notified 30 Nov 2023 under Section 18, Consumer Protection Act, 2019';
export const DPDP_INSTRUMENT = 'Digital Personal Data Protection Act, 2023';
export const ANNEXURE_TOTAL_PATTERNS = 13;
export const ANALYZED_PATTERNS = 8;

export const CCPA_CLAUSES: Record<Exclude<ClauseId, 'DPDP-6-4'>, StatutoryClause> = {
  'CCPA-1': {
    id: 'CCPA-1',
    code: 'CCPA/A1/C1',
    clauseNumber: 1,
    name: 'False Urgency',
    nameHi: 'झूठी तात्कालिकता',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 1 (False Urgency)',
    shortCitation: 'CCPA Clause 1',
    instrument: CCPA_INSTRUMENT,
    definition:
      'Falsely stating or implying a sense of urgency or scarcity so as to mislead a user into making an immediate purchase or taking an immediate action which may lead to a purchase.',
    forms: [
      'Showing false popularity of a product or service to manipulate user decision',
      'Stating that quantities of a product or service are more limited than they actually are',
    ],
    exceptions: [],
    plainEnglish: 'The app pressures you with a fake timer, fake stock count or fake demand so you decide before thinking.',
    uiSignals: ['countdown_timer', 'scarcity_badge', 'live_viewer_counter'],
  },
  'CCPA-2': {
    id: 'CCPA-2',
    code: 'CCPA/A1/C2',
    clauseNumber: 2,
    name: 'Basket Sneaking',
    nameHi: 'बास्केट स्नीकिंग',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 2 (Basket Sneaking)',
    shortCitation: 'CCPA Clause 2',
    instrument: CCPA_INSTRUMENT,
    definition:
      'Inclusion of additional items such as products, services, payments to charity or donation at the time of checkout from a platform, without the consent of the user, such that the total amount payable by the user is more than the amount payable for the product(s) or service(s) chosen by the user.',
    forms: ['Pre-ticked add-ons, insurance, donations or tips added to the cart without an affirmative opt-in'],
    exceptions: ['Addition of free samples or complimentary services', 'Addition of necessary fees disclosed at the time of purchase'],
    plainEnglish: 'Something you never chose was quietly added to your bill at checkout.',
    uiSignals: ['pre_ticked_checkbox', 'auto_added_line_item', 'default_on_toggle'],
  },
  'CCPA-3': {
    id: 'CCPA-3',
    code: 'CCPA/A1/C3',
    clauseNumber: 3,
    name: 'Confirm Shaming',
    nameHi: 'कन्फ़र्म शेमिंग',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 3 (Confirm Shaming)',
    shortCitation: 'CCPA Clause 3',
    instrument: CCPA_INSTRUMENT,
    definition:
      'Using a phrase, video, audio or any other means to create a sense of fear or shame or ridicule or guilt in the mind of the user, so as to nudge the user to act in a certain way that results in the user purchasing a product or service from the platform or continuing a subscription of a service, primarily for the purpose of making commercial gains by subverting consumer choice.',
    forms: ['Guilt-laden decline buttons ("No, I don\'t care about my family")', 'Fear-based retention copy'],
    exceptions: [],
    plainEnglish: 'Saying “no” is worded to make you feel guilty, careless or foolish.',
    uiSignals: ['confirmshame_copy', 'guilt_decline_button'],
  },
  'CCPA-4': {
    id: 'CCPA-4',
    code: 'CCPA/A1/C4',
    clauseNumber: 4,
    name: 'Forced Action',
    nameHi: 'जबरन कार्रवाई',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 4 (Forced Action)',
    shortCitation: 'CCPA Clause 4',
    instrument: CCPA_INSTRUMENT,
    definition:
      'Forcing a user into taking an action that would require the user to buy any additional good(s), or subscribe or sign up for an unrelated service, or share personal information, in order to buy or subscribe to the product or service originally intended by the user.',
    forms: [
      'Bundling an unrelated paid product with the intended purchase',
      'Requiring unrelated personal data (contacts, location) to proceed',
    ],
    exceptions: [],
    plainEnglish: 'You cannot get what you came for unless you also buy, sign up for, or share something unrelated.',
    uiSignals: ['bundled_consent', 'mandatory_addon', 'forced_toggle'],
  },
  'CCPA-5': {
    id: 'CCPA-5',
    code: 'CCPA/A1/C5',
    clauseNumber: 5,
    name: 'Subscription Trap',
    nameHi: 'सब्सक्रिप्शन ट्रैप',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 5 (Subscription Trap)',
    shortCitation: 'CCPA Clause 5',
    instrument: CCPA_INSTRUMENT,
    definition:
      'The process of making cancellation of a paid subscription impossible or a complex and lengthy process; hiding the cancellation option; forcing a user to provide payment details and/or authorisation for auto-debits for availing a free subscription; or making the instructions related to cancellation ambiguous, latent, confusing or cumbersome.',
    forms: [
      'Cancellation impossible or a complex, lengthy process',
      'Hidden cancellation option',
      'Auto-debit authorisation demanded for a free trial',
      'Ambiguous, latent, confusing or cumbersome cancellation instructions',
    ],
    exceptions: [],
    plainEnglish: 'Signing up takes one tap, but getting out is hidden, confusing or deliberately long.',
    uiSignals: ['buried_cancel_link', 'autopay_mandate_for_trial', 'multi_step_cancellation'],
  },
  'CCPA-6': {
    id: 'CCPA-6',
    code: 'CCPA/A1/C6',
    clauseNumber: 6,
    name: 'Interface Interference',
    nameHi: 'इंटरफ़ेस में हस्तक्षेप',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 6 (Interface Interference)',
    shortCitation: 'CCPA Clause 6',
    instrument: CCPA_INSTRUMENT,
    definition:
      'A design element that manipulates the user interface in ways that (a) highlights certain specific information and (b) obscures other relevant information relative to the other information, to misdirect a user from taking an action desired by her.',
    forms: ['Low-contrast or tiny decline options', 'Visually dominant accept options', 'Misleading button hierarchy'],
    exceptions: [],
    plainEnglish: 'The option the company wants is big and bright; the one you want is faint, tiny or hidden.',
    uiSignals: ['low_contrast_text', 'visual_weight_asymmetry', 'tiny_tap_target'],
  },
  'CCPA-7': {
    id: 'CCPA-7',
    code: 'CCPA/A1/C7',
    clauseNumber: 7,
    name: 'Bait and Switch',
    nameHi: 'बेट एंड स्विच',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 7 (Bait and Switch)',
    shortCitation: 'CCPA Clause 7',
    instrument: CCPA_INSTRUMENT,
    definition: "The practice of advertising a particular outcome based on the user's action but deceptively serving an alternate outcome.",
    forms: ['Advertised price or offer replaced by a different one after the user acts'],
    exceptions: [],
    plainEnglish: 'You were shown one deal, then served a different (worse) one after you acted.',
    uiSignals: ['offer_mismatch', 'price_swap_after_action'],
  },
  'CCPA-8': {
    id: 'CCPA-8',
    code: 'CCPA/A1/C8',
    clauseNumber: 8,
    name: 'Drip Pricing',
    nameHi: 'ड्रिप प्राइसिंग',
    citation: 'Guidelines for Prevention and Regulation of Dark Patterns, 2023 — Annexure 1, Clause 8 (Drip Pricing)',
    shortCitation: 'CCPA Clause 8',
    instrument: CCPA_INSTRUMENT,
    definition:
      'A practice whereby (i) elements of prices are not revealed upfront or are revealed surreptitiously within the user experience; or (ii) the price is revealed post-confirmation of purchase, i.e. charging an amount higher than the amount disclosed at checkout; or (iii) a product or service is advertised as free without appropriate disclosure that continued use requires in-app purchase; or (iv) a user is prevented from availing a service already paid for unless something additional is purchased.',
    forms: [
      'Price elements not revealed upfront / revealed surreptitiously',
      'Higher amount charged than disclosed at checkout',
      '“Free” without disclosing required in-app purchases',
      'Paid service withheld unless something extra is bought',
    ],
    exceptions: [
      'Marketplace e-commerce entities are not liable for price changes by third-party sellers or other factors beyond their control',
    ],
    plainEnglish: 'Fees appear step by step, so the final price is higher than the one you were first shown.',
    uiSignals: ['late_fee_reveal', 'collapsed_fee_row', 'price_increase_between_steps'],
  },
};

export const DPDP_SECTION_6_4: StatutoryClause = {
  id: 'DPDP-6-4',
  code: 'DPDP/S6(4)',
  clauseNumber: null,
  name: 'Consent Withdrawal Asymmetry',
  nameHi: 'सहमति वापसी में असमानता',
  citation: 'DPDP Act, 2023 — Section 6(4)',
  shortCitation: 'DPDP Sec 6(4)',
  instrument: DPDP_INSTRUMENT,
  definition:
    'Where consent given by the Data Principal is the basis of processing of personal data, such Data Principal shall have the right to withdraw her consent at any time, with the ease of doing so being comparable to the ease with which such consent was given.',
  forms: ['Withdrawal of consent materially harder than giving it (extra screens, taps, dialogs)'],
  exceptions: [],
  plainEnglish: 'Taking back permission to use your data must be as easy as giving it — here it is not.',
  uiSignals: ['bundled_consent', 'consent_withdrawal_depth', 'pre_ticked_data_sharing'],
};

export const STATUTORY_CLAUSES: Record<ClauseId, StatutoryClause> = {
  ...CCPA_CLAUSES,
  'DPDP-6-4': DPDP_SECTION_6_4,
};

export const CCPA_CLAUSE_LIST: StatutoryClause[] = (
  ['CCPA-1', 'CCPA-2', 'CCPA-3', 'CCPA-4', 'CCPA-5', 'CCPA-6', 'CCPA-7', 'CCPA-8'] as const
).map((id) => CCPA_CLAUSES[id]);

export const ALL_CLAUSE_LIST: StatutoryClause[] = [...CCPA_CLAUSE_LIST, DPDP_SECTION_6_4];

export function isClauseId(value: unknown): value is ClauseId {
  return typeof value === 'string' && value in STATUTORY_CLAUSES;
}

export function getClause(id: ClauseId): StatutoryClause {
  return STATUTORY_CLAUSES[id];
}

export function isCcpaClause(id: ClauseId): boolean {
  return id !== 'DPDP-6-4';
}

/** National Consumer Helpline filing channels referenced in the dossier. */
export const NCH_CHANNELS = {
  tollFree: '1915',
  portal: 'https://consumerhelpline.gov.in',
  eDaakhil: 'https://edaakhil.nic.in',
} as const;
