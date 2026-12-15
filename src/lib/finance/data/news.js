/*
 * Company & sector intelligence for each persona's cockpit. Illustrative items;
 * every persona has its own, so no two cockpits show the same news.
 */
const tabs = (company, sector, global, reg) => [
  { id: 'company', label: 'Company', items: company },
  { id: 'sector', label: 'Sector & Competition', items: sector },
  { id: 'global', label: 'Global', items: global },
  { id: 'reg', label: 'Regulatory & Statutory', items: reg },
];

export const NEWS_BY_PERSONA = {
  cfo: tabs(
    [
      { tag: 'Results', text: 'Q1 FY27 results announced — revenue up <b>8.4%</b> YoY', meta: 'Investor Relations · Today' },
      { tag: 'Ops', text: 'Plant 6 (Pune) commissioned ahead of schedule', meta: 'Manufacturing Ops · 4 days ago' },
      { tag: 'Rating', text: 'Credit rating outlook revised to <b>Positive</b>', meta: 'Rating agency · 1 week ago' },
    ],
    [
      { tag: 'Peer', text: 'Peer X reports <b>15.1%</b> EBITDA margin for Q1', meta: 'Industry tracker · 2 days ago' },
      { tag: 'Macro', text: 'Manufacturing PMI rises to <b>58.2</b> in July', meta: 'S&P Global · 1 day ago' },
      { tag: 'M&A', text: 'Auto-components consolidation: two mid-caps announce merger', meta: 'Deal tracker · 3 days ago' },
    ],
    [
      { tag: 'Global', text: 'US Fed holds rates steady; dollar index little changed', meta: 'Reuters · 1 day ago' },
      { tag: 'Global', text: 'Global capex intentions at a <b>3-year high</b>', meta: 'Survey · 4 days ago' },
      { tag: 'Global', text: 'Global supply-chain pressure index eases for 3rd month', meta: 'NY Fed · 3 days ago' },
    ],
    [
      { tag: 'Regulatory', text: 'SEBI tightens related-party transaction disclosure norms', meta: 'SEBI · 5 days ago' },
      { tag: 'Regulatory', text: 'MCA proposes amendments to CSR reporting norms', meta: 'MCA · 2 days ago' },
      { tag: 'Regulatory', text: 'Board evaluation guidance updated for listed entities', meta: 'SEBI · 1 week ago' },
    ],
  ),
  controller: tabs(
    [
      { tag: 'Close', text: 'Day-3 soft close piloted at <b>2 entities</b>', meta: 'R2R · Yesterday' },
      { tag: 'Audit', text: 'Statutory auditors begin interim fieldwork next week', meta: 'Finance Controls · 2 days ago' },
      { tag: 'Systems', text: 'Intercompany module upgrade scheduled for month-end freeze', meta: 'Finance IT · 4 days ago' },
    ],
    [
      { tag: 'Peer', text: 'Peer Y cuts close cycle to <b>4 days</b> with continuous reconciliation', meta: 'CFO forum · 3 days ago' },
      { tag: 'Benchmark', text: 'Top-quartile manufacturers close in <b>3.9 days</b>', meta: 'Benchmark study · 1 week ago' },
      { tag: 'Practice', text: 'Auditors flag manual journals as a top control risk this year', meta: 'Audit survey · 5 days ago' },
    ],
    [
      { tag: 'Global', text: 'IASB finalises new presentation standard for P&L subtotals', meta: 'IFRS Foundation · 2 days ago' },
      { tag: 'Global', text: 'PCAOB proposes stricter quality-control standards', meta: 'PCAOB · 6 days ago' },
      { tag: 'Global', text: 'Global e-invoicing mandates expand to <b>12 more countries</b>', meta: 'Tax tracker · 1 week ago' },
    ],
    [
      { tag: 'Regulatory', text: 'ICAI issues guidance on audit trail (edit log) compliance', meta: 'ICAI · 3 days ago' },
      { tag: 'Regulatory', text: 'Schedule III amendment: new ageing disclosures for payables', meta: 'MCA · 1 week ago' },
      { tag: 'Regulatory', text: 'CARO reporting checklist updated for FY27', meta: 'ICAI · 2 weeks ago' },
    ],
  ),
  fpna: tabs(
    [
      { tag: 'Plan', text: 'FY28 budget kick-off: driver-based template rolled out to <b>9 BUs</b>', meta: 'FP&A · Today' },
      { tag: 'Ops', text: 'Plant 4 die change lifts scrap rate by <b>0.4pts</b>', meta: 'Manufacturing Ops · 2 days ago' },
      { tag: 'Sales', text: 'Aftermarket order book up <b>12%</b> quarter-on-quarter', meta: 'Sales Ops · 5 days ago' },
    ],
    [
      { tag: 'Input costs', text: 'Steel input costs up <b>3%</b> quarter-on-quarter', meta: 'Commodity desk · 5 days ago' },
      { tag: 'Peer', text: 'Peer Z guides FY margin <b>50bps</b> lower on raw materials', meta: 'Earnings call · 3 days ago' },
      { tag: 'Demand', text: 'Commercial-vehicle volumes forecast to grow <b>7%</b> this year', meta: 'Industry body · 1 week ago' },
    ],
    [
      { tag: 'Global', text: 'China manufacturing PMI slips to 49.8, below expansion', meta: 'Bloomberg · 2 days ago' },
      { tag: 'Global', text: 'Aluminium prices hit a <b>9-month high</b> on supply cuts', meta: 'LME · 4 days ago' },
      { tag: 'Global', text: 'IMF trims global growth forecast to <b>3.0%</b>', meta: 'IMF · 1 week ago' },
    ],
    [
      { tag: 'Regulatory', text: 'PLI scheme disbursement timelines revised for FY27', meta: 'DPIIT · 4 days ago' },
      { tag: 'Regulatory', text: 'Revised segment-reporting guidance under Ind AS 108', meta: 'ICAI · 1 week ago' },
      { tag: 'Regulatory', text: 'Energy-efficiency norms tightened for industrial motors', meta: 'BEE · 2 weeks ago' },
    ],
  ),
  'ops-p2p': tabs(
    [
      { tag: 'Ops', text: 'New automated AP workflow live across <b>3 plants</b>', meta: 'Finance Transformation · 2 days ago' },
      { tag: 'GBS', text: 'Shared-services centre adds a second shift for invoice processing', meta: 'GBS · 4 days ago' },
      { tag: 'Vendors', text: 'Vendor portal onboarding reaches <b>68%</b> of active suppliers', meta: 'Procurement · 1 week ago' },
    ],
    [
      { tag: 'Peer', text: 'Peer GBS reaches <b>80%</b> touchless invoice processing', meta: 'GBS network · 3 days ago' },
      { tag: 'Practice', text: 'Dynamic-discounting platforms report <b>2x</b> early-payment uptake', meta: 'Analyst note · 1 week ago' },
      { tag: 'Practice', text: 'AI invoice capture accuracy crosses 95% in industry trials', meta: 'Analyst note · 5 days ago' },
    ],
    [
      { tag: 'Global', text: 'Container freight rates fall <b>8%</b> on Asia–Europe lanes', meta: 'Freight index · 2 days ago' },
      { tag: 'Global', text: 'EU late-payment directive revision moves forward', meta: 'European Commission · 6 days ago' },
      { tag: 'Global', text: 'Peppol e-invoicing adoption accelerates across Asia-Pacific', meta: 'Industry tracker · 1 week ago' },
    ],
    [
      { tag: 'Regulatory', text: 'MSME 45-day payment rule: disclosure checks tightened', meta: 'MSME Ministry · 3 days ago' },
      { tag: 'Regulatory', text: 'TReDS onboarding mandated for more buyer segments', meta: 'RBI · 1 week ago' },
      { tag: 'Regulatory', text: 'TDS on purchase of goods: threshold clarification issued', meta: 'CBDT · 2 weeks ago' },
    ],
  ),
  'ops-o2c': tabs(
    [
      { tag: 'Ops', text: 'Customer self-service portal live for the <b>top 200</b> accounts', meta: 'Order-to-Cash · 3 days ago' },
      { tag: 'Ops', text: 'Cash-application bot now matches <b>88%</b> of receipts automatically', meta: 'Finance Transformation · 1 week ago' },
      { tag: 'Credit', text: 'Credit policy refresh approved for export distributors', meta: 'Credit Committee · 5 days ago' },
    ],
    [
      { tag: 'Benchmark', text: 'Median DSO for export manufacturers at <b>54 days</b>', meta: 'Working-capital study · 1 week ago' },
      { tag: 'Peer', text: 'Peer reports <b>96%</b> electronic receipts after a business-UPI rollout', meta: 'Industry tracker · 4 days ago' },
      { tag: 'Practice', text: 'Collections analytics cuts dispute cycle time by a third in industry pilots', meta: 'Analyst note · 1 week ago' },
    ],
    [
      { tag: 'Global', text: 'Trade-credit insurers flag rising payment delays in Europe', meta: 'Credit insurer report · 3 days ago' },
      { tag: 'Global', text: 'Cross-border instant-payment links expand across ASEAN', meta: 'Payments tracker · 6 days ago' },
      { tag: 'Global', text: 'US importers stretch payment terms by an average of <b>4 days</b>', meta: 'Trade survey · 2 weeks ago' },
    ],
    [
      { tag: 'Regulatory', text: 'e-Invoicing threshold lowered: more B2B invoices need an IRN', meta: 'GSTN · 1 week ago' },
      { tag: 'Regulatory', text: 'Export-proceeds realisation window clarified under FEMA', meta: 'RBI · 2 weeks ago' },
      { tag: 'Regulatory', text: 'e-Way Bill validity rules revised for over-dimensional cargo', meta: 'GSTN · 2 weeks ago' },
    ],
  ),
  treasury: tabs(
    [
      { tag: 'Funding', text: 'Working-capital line renewal term sheet received at <b>−15bps</b>', meta: 'Banking Relations · Yesterday' },
      { tag: 'Cash', text: 'Cash pooling extended to <b>2 more entities</b>', meta: 'Treasury Ops · 4 days ago' },
      { tag: 'Risk', text: 'Hedge accounting documentation refreshed for EUR forwards', meta: 'Treasury · 1 week ago' },
    ],
    [
      { tag: 'Markets', text: 'Corporate bond spreads tighten <b>12bps</b> for AA issuers', meta: 'Bond desk · 2 days ago' },
      { tag: 'Peer', text: 'Peer W raises ₹500 Cr via sustainability-linked loan', meta: 'Deal tracker · 5 days ago' },
      { tag: 'FX', text: 'INR implied volatility falls to a <b>2-year low</b>', meta: 'FX desk · 3 days ago' },
    ],
    [
      { tag: 'Global', text: 'ECB signals a pause after the latest rate cut', meta: 'Reuters · 1 day ago' },
      { tag: 'Global', text: 'EUR/INR breaks <b>92.0</b> on euro strength', meta: 'FX market · 2 days ago' },
      { tag: 'Global', text: 'Global trade-finance gap estimated at <b>$2.5 trillion</b>', meta: 'ADB · 1 week ago' },
    ],
    [
      { tag: 'Regulatory', text: 'RBI updates hedging framework for authorised dealers', meta: 'RBI · 4 days ago' },
      { tag: 'Regulatory', text: 'ECB (external commercial borrowing) limits raised', meta: 'RBI · 1 week ago' },
      { tag: 'Regulatory', text: 'FEMA reporting timelines revised for overseas investments', meta: 'RBI · 2 weeks ago' },
    ],
  ),
  tax: tabs(
    [
      { tag: 'Tax', text: 'Advance-tax instalment computation completed for <b>Entity IN-01</b>', meta: 'Direct Tax · Today' },
      { tag: 'Tax', text: 'Tax SLA adherence up to <b>91%</b> from 88%', meta: 'Tax operations · Yesterday' },
      { tag: 'Litigation', text: 'High Court escalation lifts group litigation exposure', meta: 'Litigation tracker · 3 days ago' },
    ],
    [
      { tag: 'Peer', text: 'Peer manufacturers move GST compliance onto single-platform suites', meta: 'Tax technology survey · 4 days ago' },
      { tag: 'Benchmark', text: 'Typical exact-match rate for GST invoices is <b>50–60%</b>', meta: 'GST@8 survey · 1 week ago' },
      { tag: 'Practice', text: 'AI-drafted notice responses cut preparation time by <b>40%</b>', meta: 'Analyst note · 5 days ago' },
    ],
    [
      { tag: 'Global', text: 'Pillar Two: more jurisdictions confirm qualified domestic minimum taxes', meta: 'OECD tracker · 2 days ago' },
      { tag: 'Global', text: 'UK confirms transfer-pricing documentation changes for FY27', meta: 'HMRC · 6 days ago' },
      { tag: 'Global', text: 'GloBE safe-harbour guidance extended by one year', meta: 'OECD · 1 week ago' },
    ],
    [
      { tag: 'Regulatory', text: 'GST Council flags e-invoicing threshold change from Q3', meta: 'CBIC · 4 days ago' },
      { tag: 'Regulatory', text: 'Invoice Management System (IMS) actions become mandatory before GSTR-3B', meta: 'GSTN · 1 week ago' },
      { tag: 'Regulatory', text: 'CBDT notifies revised Form 26AS reconciliation timelines', meta: 'CBDT · 2 weeks ago' },
    ],
  ),
};

/** The tabs a persona's cockpit shows. */
export function newsFor(personaId) {
  return NEWS_BY_PERSONA[personaId] || NEWS_BY_PERSONA.cfo;
}
