/*
 * Finance personas: illustrative data for a diversified manufacturing group.
 * Every cockpit is distinct: no metric tile, value, action, news item or copilot
 * answer appears for more than one persona.
 * The Tax Head draws on the KPMG tax transformation walkthrough (Day in the Life,
 * Tax Head lens), with the entities made generic.
 */
export const PERSONAS = [
  {
    id: 'cfo',
    name: 'CFO / Finance Head',
    role: 'Strategic',
    avatar: 'CF',
    focus: 'Enterprise-wide performance, renewable operations, capital allocation, board narrative.',
    // The client's Renewable Energy Operations KPI list, then enterprise performance, on one line.
    metricGroups: [
      {
        label: 'CFO · Renewable energy operations & enterprise performance',
        oneLine: true,
        metrics: ['capacity_change', 'annual_generation', 'cuf', 'gen_vs_ppa', 'revenue_growth', 'ebitda_growth', 'fcf', 'cost_to_serve', 'cash_position'],
      },
    ],
    metrics: [],
    insights: [
      { text: 'Cost-to-serve is 1.4% of revenue vs. 0.8% top-quartile — a 0.6pt margin opportunity hiding in transactional finance.', level: 'red' },
      { text: 'Generation is running at 97.4% of PPA requirements; a weak wind season is the main gap and carries about ₹18 Cr of shortfall-penalty exposure.', level: 'amber' },
      { text: 'Free cash flow of ₹310 Cr (rolling) is ahead of plan, giving room to fund the AP automation Phase 2 business case.', level: 'green' },
    ],
    ask: 'What is driving EBITDA growth this quarter?',
    answers: [
      'EBITDA growth of 9.6% YoY is led by Aftermarket & Services (+150bps margin) and Industrial Equipment (+90bps); Consumer Appliances is the drag at −60bps.',
      'Free cash flow is ₹310 Cr on a rolling basis, ahead of plan by ~₹18 Cr, mainly from lower capex phasing in Plant 6.',
      'Operational capacity rose by 450 MW this year to 5.2 GW; CUF is 24.8% (solar 26.1%, wind 22.9%), giving 10,870 MU of generation over the last 12 months.',
    ],
  },
  {
    id: 'controller',
    name: 'Controller / R2R Lead',
    role: 'Close & Compliance',
    avatar: 'CT',
    focus: 'Financial close, general ledger, reconciliations, fixed asset accounting and controls.',
    // Leads with the client's R2R KPI list, then the close-quality KPIs.
    metricGroups: [
      { label: 'R2R · Close, reconciliations & fixed asset accounting', oneLine: true, metrics: ['open_recon_items', 'close_cycle_days', 'manual_je', 'fa_cap_timeliness', 'fa_register_accuracy', 'physical_verification'] },
      { label: 'R2R · Fixed asset accounting (continued)', metrics: ['asset_retirement', 'depreciation_accuracy', 'cwip_conversion', 'unrecorded_assets', 'fa_recon_completion'] },
      { label: 'R2R · Close quality & controls', metrics: ['je_backlog', 'ic_mismatch', 'control_exceptions', 'recon_completion'] },
    ],
    metrics: [],
    insights: [
      { text: 'Month-end close of 6.2 days sits 2.3 days behind top-quartile — mostly attributable to manual journals, which are 28% of all entries.', level: 'red' },
      { text: 'Only 44% of CWIP was capitalised this quarter; ₹96 Cr of projects already in use at Plant 6 still sits in CWIP, understating depreciation.', level: 'amber' },
      { text: 'Physical verification is 82% complete, and 2.6% of the assets verified so far were missing from the fixed asset register.', level: 'amber' },
    ],
    ask: 'Which entities are holding up this month’s close?',
    answers: [
      'Two entities are behind: Entity IN-07 (checklist at 92%, 3 tasks left) and Plant 3, where 11 flagged journal entries await sign-off.',
      'There are 312 open reconciliation items; balance-sheet reconciliation is 87% complete, and the open accounts are mostly GR/IR clearing and inter-plant stock transfers.',
      'CWIP stands at ₹218 Cr. ₹96 Cr relates to Plant 6 lines already in production and can be capitalised once the completion certificates are signed.',
    ],
  },
  {
    id: 'fpna',
    name: 'FP&A Lead',
    role: 'Planning & Foresight',
    avatar: 'FP',
    focus: 'Budgeting, forecasting, scenario planning, decision support.',
    // Leads with the client's FP&A KPI list, then the cost and planning-cycle KPIs, on one line.
    metricGroups: [
      { label: 'FP&A · Performance, budgeting & forecasting', oneLine: true, metrics: ['ebitda', 'ebitda_margin', 'roce', 'budget_accuracy', 'forecast_accuracy', 'mfg_cost_variance', 'plan_cycle_days'] },
    ],
    metrics: [],
    insights: [
      { text: 'Forecast accuracy at 84% is within reach of top-quartile (90%+) — rolling-forecast automation is the fastest lever.', level: 'green' },
      { text: 'Budget accuracy is 96.2%; the 3.8% gap is driven by Plant 4 raw-material cost overruns.', level: 'amber' },
      { text: 'ROCE at 12.6% trails plan by ~40bps this quarter — worth a capital-allocation review before the Plant 5 capex decision.', level: 'amber' },
    ],
    ask: 'Why is Plant 4 over budget?',
    answers: [
      'Plant 4 is 3.8% over budget: steel and aluminium inputs rose 3.1% on the RM index, and scrap recovery fell 0.4pts after a die change.',
      'EBITDA is ₹710 Cr on a rolling 12-month basis at a 14.2% margin, about 60bps below the FY plan; two-thirds of the gap is raw-material cost, one-third freight.',
      'Manufacturing cost variance is 2.1% against standard, concentrated in Tooling & Dies, where machine hours ran 6% over.',
    ],
  },
  // The transactional ops role, split by process. Each cockpit leads with the client's
  // KPI list for that process, then the KPIs from the P2P and O2C slides.
  // oneLine: all of the group's tiles on a single line.
  {
    id: 'ops-p2p',
    name: 'Transactional Ops Lead (P2P)',
    role: 'Shared Services / GBS · Procure-to-Pay',
    avatar: 'P2',
    focus: 'Invoice-to-pay throughput: accounts payable, vendor payments and supplier experience.',
    metricGroups: [
      { label: 'P2P · Vendor payments & processing efficiency', oneLine: true, metrics: ['payment_on_time', 'early_pay_discount', 'invoice_backlog', 'inv_processed_mtd', 'invoice_tat', 'first_pass_yield'] },
      { label: 'P2P · Automation & service levels', metrics: ['touchless_pct', 'ocr_accuracy', 'exception_queue', 'sla_adherence'] },
      { label: 'P2P · Supplier experience, accounting, compliance & controls', oneLine: true, metrics: ['offcycle_payments', 'supplier_query_ratio', 'supplier_query_tat', 'grir_ageing', 'inv_accounting_accuracy', 'tax_payment_accuracy', 'duplicate_payments'] },
    ],
    metrics: [],
    insights: [
      { text: 'Touchless invoice rate of 42% trails the 60–75% best-practice band — the largest single efficiency gap in the finance value chain.', level: 'red' },
      { text: 'Early-payment discounts are captured on only 36% of eligible invoices — about ₹7.3 Cr a year left on the table.', level: 'amber' },
      { text: 'Invoice backlog of 1,240 is concentrated in 3 vendor categories.', level: 'amber' },
    ],
    ask: 'Where is the invoice backlog stuck?',
    answers: [
      'Of the 1,240 pending invoices, 410 are older than 7 days; most sit with packaging, logistics and MRO vendors awaiting GRN.',
      'The exception queue holds 96 items: 58 price mismatches, 23 missing POs and 15 duplicate suspects.',
      'Of ₹11.4 Cr in early-payment discounts offered this year, ₹4.1 Cr was captured (36%); most misses were invoices approved after the 10-day discount window.',
    ],
  },
  {
    id: 'ops-o2c',
    name: 'Transactional Ops Lead (O2C)',
    role: 'Shared Services / GBS · Order-to-Cash',
    avatar: 'O2',
    focus: 'Order-to-cash throughput: revenue realisation, receivables, collections and customer disputes.',
    metricGroups: [
      { label: 'O2C · Revenue realisation, receivables & collections', oneLine: true, metrics: ['revenue_ytd', 'avg_tariff', 'dso', 'overdue_receivables', 'dispute_timeliness', 'e_receipt_rate'] },
      { label: 'O2C · Revenue closure, assurance & ticket management', oneLine: true, metrics: ['revenue_close_wd', 'receivables_close_wd', 'interface_fallouts', 'customer_recon_completion', 'revenue_leakage', 'open_tickets', 'tickets_under_30', 'max_ticket_ageing'] },
    ],
    metrics: [],
    insights: [
      { text: 'Overdue receivables stand at ₹186 Cr; ₹26 Cr is more than 60 days past due, led by three export invoices worth ₹7.8 Cr.', level: 'red' },
      { text: 'Only 78% of customer disputes are resolved within SLA — 14 are open past SLA, mostly pricing and short-shipment claims.', level: 'amber' },
      { text: 'Electronic receipts now make up 93% of collections, cutting manual cash-application effort.', level: 'green' },
    ],
    ask: 'Which receivables are overdue?',
    answers: [
      'Overdue receivables total ₹186 Cr: ₹112 Cr is 1–30 days, ₹48 Cr is 31–60 days and ₹26 Cr is over 60 days; the oldest are three export invoices at up to 74 days.',
      'DSO is 54 days, in line with the median for export manufacturers; the export book runs at 61 days and the domestic book at 47.',
      'Revenue is ₹2,860 Cr year to date, and average tariff realisation is ₹4.6/kWh, up 3% on last year after revised PPA tariffs took effect.',
    ],
  },
  {
    id: 'treasury',
    name: 'Treasury & Risk Lead',
    role: 'Liquidity & Exposure',
    avatar: 'TR',
    focus: 'Cash, liquidity, debt servicing, funding, FX and working capital execution.',
    // The client's Treasury & Cash Management KPI list, then FX and funding: one line,
    // with Read more opening the rest in lines of 7.
    metricGroups: [
      {
        label: 'Treasury · Cash, liquidity & debt management',
        oneLine: true,
        perLine: 7,
        metrics: ['operating_cash_flow', 'ccc', 'net_liquidity', 'cfads', 'dscr', 'net_debt_ebitda', 'cash_13wk', 'liquidity_coverage', 'debt_service_timeliness', 'borrowing_cost', 'covenant_compliance', 'fx_exposure', 'funding_headroom', 'covenant_status'],
      },
    ],
    metrics: [],
    insights: [
      { text: 'FX exposure ($18M unhedged) is above policy threshold, despite 88% cash forecast accuracy over 13 weeks.', level: 'red' },
      { text: 'DSCR of 1.62x on ₹520 Cr of CFADS sits well above the 1.30x lender minimum, and all 11 covenants are met.', level: 'green' },
      { text: 'CCC of 46 days trails peer median (34 days) by 12 days — the single largest cash-unlock opportunity.', level: 'red' },
    ],
    ask: 'How much of our FX exposure is unhedged?',
    answers: [
      'Unhedged exposure is $18M against a $12M policy limit; 70% of it is EUR receivables from the Europe export book.',
      'Net debt to EBITDA is 1.98x against a 3.0x covenant, 34% headroom; a ₹200 Cr drawdown for Plant 5 would bring headroom to about 25%.',
      'The cash conversion cycle is 46 days: DSO 54, DIO 39 and DPO 47; inventory days rose 2 this month on a steel pre-buy.',
    ],
  },
  {
    id: 'tax',
    name: 'Tax Head',
    role: 'Direct & Indirect Tax',
    avatar: 'TX',
    focus: 'Cross-tax control across Direct Tax, GST, Transfer Pricing and Pillar Two: deadlines, notices, litigation and escalations.',
    metrics: ['statutory_status', 'tax_obligations', 'open_notices', 'itc_at_risk', 'pr2b_match', 'group_etr', 'tax_sla'],
    insights: [
      { text: '3 non-filing vendors account for 74% of the ITC mismatch this period — ₹8.9 Cr of input tax credit is at risk.', level: 'red' },
      { text: 'Purchase-register to GSTR-2B auto-match is 58% vs. an 85%+ target; automation would cut the monthly reconciliation from 4–8 days to 2–3.', level: 'amber' },
      { text: 'Tax SLA adherence rose to 91% from 88% at the last check, as notice tracking and reminders moved onto one platform.', level: 'green' },
    ],
    ask: 'What is the status of notice NT/2026/0139?',
    answers: [
      'Notice NT/2026/0139 is due in 7 days. 6 of 8 supporting documents are matched from the repository; 2 are still outstanding from the shared-services team.',
      'The Q3 advance-tax instalment for Entity IN-01 closes today; the computation is complete and awaiting your sign-off before treasury pays the challan.',
      'Group ETR averages 32.7% against a 22.6% statutory rate; the UK subsidiary’s variance is the largest driver and has been escalated for review.',
    ],
  },
];

// A persona with metric groups lists the same metrics, in order, as its flat list.
for (const p of PERSONAS) if (p.metricGroups) p.metrics = p.metricGroups.flatMap((g) => g.metrics);

export const PLACEHOLDER_PERSONAS = [
  'Internal Audit Lead',
  'GBS / Shared Services Head',
  'Finance Business Partner',
];

export const ACTION_LIBRARY = {
  cfo: [
    {
      title: 'Approve AP automation Phase 2 budget (₹3.2 Cr)',
      sev: 'high',
      meta: 'Finance Transformation · due Friday',
      breakdown: [
        ['Requested', '₹3.2 Cr'],
        ['Payback', '9 months'],
        ['Annualised impact', '₹14.0 Cr/yr'],
      ],
      steps: [
        'Review the business case',
        'Confirm funding source',
        'Sign off with CFO office',
        'Notify transformation team',
      ],
      goTo: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
    },
    {
      title: 'Plant 5 capex case (₹185 Cr) awaiting investment decision',
      sev: 'med',
      meta: 'Capital Allocation Committee · Thursday',
      breakdown: [
        ['Capex requested', '₹185 Cr'],
        ['Project IRR', '17.4%'],
        ['ROCE impact (Yr 3)', '+60bps'],
      ],
      steps: [
        'Review the investment appraisal',
        'Stress-test volume and steel-price scenarios',
        'Decide: approve, phase or defer',
      ],
      goTo: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-capex', l3: 'capex-appraisal' },
    },
    {
      title: 'Board pack: Q2 EBITDA bridge needs final sign-off',
      sev: 'med',
      meta: 'Board Reporting · due Monday',
      breakdown: [
        ['EBITDA growth', '9.6% YoY'],
        ['Largest drag', 'Consumer Appliances −60bps'],
        ['Pages pending', '3 of 24'],
      ],
      steps: [
        'Review the bridge commentary',
        'Confirm segment numbers with FP&A',
        'Release the pack to the Company Secretary',
      ],
      goTo: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
    },
    {
      title: 'Sign off FX hedging policy update',
      sev: 'low',
      meta: 'Treasury · awaiting CFO review',
      breakdown: [
        ['Current hedge ratio', '62%'],
        ['Proposed', '75%'],
        ['Review window', '5 working days'],
      ],
      steps: [
        'Review Treasury recommendation',
        'Check covenant implications',
        'Approve or request changes',
      ],
      goTo: { view: 'domain', l1: 'treasury-tower', l2: 'tre-risk', l3: 'fx-exposure-mgmt' },
    },
  ],
  controller: [
    {
      title: '38 journal entries flagged for review',
      sev: 'high',
      meta: 'R2R · Anomaly Detection Agent · 22 min ago',
      breakdown: [
        ['Plant 1', '12 entries'],
        ['Plant 3', '11 entries'],
        ['Plant 5', '9 entries'],
        ['Other', '6 entries'],
      ],
      steps: [
        'Review flagged entries by plant',
        'Assign for sign-off',
        'Approve or escalate material items',
        'Post & close in R2R',
      ],
      goTo: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'journal-entries' },
    },
    {
      title: 'Intercompany mismatch of ₹2.4 Cr — Plant 1 vs. Plant 3',
      sev: 'med',
      meta: 'R2R Reconciliation · 1 hr ago',
      breakdown: [
        ['Plant 1 ledger', '₹18.6 Cr'],
        ['Plant 3 ledger', '₹16.2 Cr'],
        ['Variance', '₹2.4 Cr'],
      ],
      steps: [
        'Pull both entity ledgers',
        'Identify timing vs. real variance',
        'Post correcting entry',
        'Confirm with both plant controllers',
      ],
      goTo: { view: 'domain', l1: 'r2r', l2: 'r2r-ic', l3: 'ic-recon' },
    },
    {
      title: 'Close checklist for Entity IN-07 at 92%',
      sev: 'low',
      meta: 'Close Tracker · Today, 06:00',
      breakdown: [
        ['Completed', '92%'],
        ['Remaining', '3 tasks'],
      ],
      steps: [
        'Complete remaining close tasks',
        'Confirm sign-off from local controller',
        'Lock entity for consolidation',
      ],
      goTo: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'account-recon' },
    },
    {
      title: 'CWIP of ₹96 Cr ready to capitalise — Plant 6',
      sev: 'med',
      meta: 'Fixed Asset Accounting · quarter-end in 9 days',
      breakdown: [
        ['Projects in use', '4'],
        ['Value', '₹96 Cr'],
        ['Depreciation not yet charged', '₹2.1 Cr'],
      ],
      steps: [
        'Collect the completion certificates from Projects',
        'Capitalise the assets with put-to-use dates',
        'Post the catch-up depreciation',
        'Update the fixed asset register',
      ],
      goTo: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
    },
    {
      title: 'Physical verification: 63 assets not in the register — Plant 2',
      sev: 'low',
      meta: 'Fixed Asset Management · verification round 3 of 4',
      breakdown: [
        ['Assets verified', '2,410'],
        ['Not in register', '63'],
        ['Tagged but not found', '18'],
      ],
      steps: [
        'Confirm the 63 assets with the plant engineering team',
        'Record them in the register at the right cost and date',
        'Investigate the 18 missing assets and propose write-offs',
      ],
      goTo: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
    },
  ],
  fpna: [
    {
      title: 'Rolling forecast needs refresh — RM index updated',
      sev: 'med',
      meta: 'FP&A · 5 hrs ago',
      breakdown: [
        ['RM index change', '+3.1%'],
        ['Forecast impact', '~₹8 Cr'],
      ],
      steps: [
        'Pull updated raw-material index',
        'Re-run rolling forecast model',
        'Flag material variances to CFO',
      ],
      goTo: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-analysis', l3: 'scenario-modelling' },
    },
    {
      title: 'Plant 4 budget variance needs commentary',
      sev: 'med',
      meta: 'Variance Analysis · Today',
      breakdown: [
        ['Variance', '3.8%'],
        ['Driver', 'Raw-material overrun'],
      ],
      steps: [
        'Draft variance commentary',
        'Validate with Plant 4 controller',
        'Submit for CFO review',
      ],
      goTo: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-analysis', l3: 'variance-analysis-fpna' },
    },
    {
      title: 'FY28 budget calendar: 4 business units yet to submit',
      sev: 'low',
      meta: 'Planning & Budgeting · due in 9 days',
      breakdown: [
        ['Submitted', '5 of 9 BUs'],
        ['Cycle so far', '31 of 52 days'],
      ],
      steps: [
        'Send reminders to the 4 pending BUs',
        'Pre-fill drivers from the rolling forecast',
        'Schedule the first consolidation review',
      ],
      goTo: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-plan', l3: 'annual-budget' },
    },
  ],
  'ops-p2p': [
    {
      title: 'Invoice backlog spike — 1,240 pending',
      sev: 'high',
      meta: 'P2P · Today',
      breakdown: [
        ['>7 days old', '410'],
        ['3–7 days', '520'],
        ['<3 days', '310'],
      ],
      steps: [
        'Run AP Exception Copilot on the backlog',
        'Prioritise items >7 days old',
        'Escalate vendor-blocked items',
      ],
      goTo: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
    },
    {
      title: 'Top 10 vendor disputes in queue',
      sev: 'med',
      meta: 'Vendor Management · Today',
      breakdown: [
        ['Payment delay disputes', '6'],
        ['Pricing disputes', '4'],
      ],
      steps: [
        'Review the dispute queue',
        'Resolve or escalate each case',
        'Update vendor on status',
      ],
      goTo: { view: 'domain', l1: 'p2p', l2: 'p2p-vendor', l3: 'vendor-query' },
    },
    {
      title: 'Early-payment discounts expiring — 42 invoices, ₹0.6 Cr',
      sev: 'med',
      meta: 'Vendor Payments · discount windows close in 3 days',
      breakdown: [
        ['Invoices', '42'],
        ['Discount value', '₹0.6 Cr'],
        ['Window closes', '3 days'],
      ],
      steps: [
        'Fast-track approval of the 42 invoices',
        'Schedule them in the next payment run',
        'Confirm the discount taken with each vendor',
      ],
      goTo: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
    },
  ],
  'ops-o2c': [
    {
      title: 'Export receivables over 60 days — 3 large invoices',
      sev: 'med',
      meta: 'O2C Collections · 3 hrs ago',
      breakdown: [
        ['Invoices', '3'],
        ['Value', '₹7.8 Cr'],
        ['Oldest', '74 days'],
      ],
      steps: [
        'Send the dunning sequence to each customer',
        'Check for open credit notes or disputes',
        'Escalate to the account owner if unpaid in 5 days',
      ],
      goTo: { view: 'domain', l1: 'o2c', l2: 'o2c-credit', l3: 'collections-dunning' },
    },
    {
      title: 'Customer disputes past SLA — 14 open',
      sev: 'med',
      meta: 'Customer Dispute Management · Today',
      breakdown: [
        ['Pricing', '8'],
        ['Short shipment', '4'],
        ['Quality', '2'],
      ],
      steps: [
        'Review the 14 disputes by type',
        'Issue credit notes where the claim is valid',
        'Reject with evidence where it is not',
        'Update each customer and close the case',
      ],
      goTo: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
    },
    {
      title: 'Unapplied receipts of ₹3.2 Cr awaiting remittance advice',
      sev: 'low',
      meta: 'Cash Application · Yesterday',
      breakdown: [
        ['Receipts', '27'],
        ['Value', '₹3.2 Cr'],
        ['Oldest', '9 days'],
      ],
      steps: [
        'Request remittance advice from the customers',
        'Match the receipts to open invoices',
        'Post and clear them in the ledger',
      ],
      goTo: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'cash-application' },
    },
  ],
  treasury: [
    {
      title: '13-week cash forecast accuracy dipped',
      sev: 'med',
      meta: 'Treasury · Today',
      breakdown: [
        ['This week', '88%'],
        ['Last week', '92%'],
      ],
      steps: [
        'Review forecast model drift',
        'Check for one-off transactions',
        'Re-validate with entity treasurers',
      ],
      goTo: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
    },
    {
      title: 'Unhedged FX exposure above policy threshold',
      sev: 'high',
      meta: 'Risk Management · Today',
      breakdown: [
        ['Current exposure', '$18M'],
        ['Policy threshold', '$12M'],
      ],
      steps: [
        'Review exposure by currency',
        'Propose hedge instruments',
        'Get CFO sign-off',
      ],
      goTo: { view: 'domain', l1: 'treasury-tower', l2: 'tre-risk', l3: 'fx-exposure-mgmt' },
    },
    {
      title: 'Working-capital line renewal — term sheet received',
      sev: 'low',
      meta: 'Banking Relations · Yesterday',
      breakdown: [
        ['Facility', '₹450 Cr'],
        ['Pricing change', '−15bps'],
        ['Expiry', '45 days'],
      ],
      steps: [
        'Compare the term sheet with the current facility',
        'Check covenant definitions',
        'Recommend renewal to the CFO',
      ],
      goTo: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
    },
  ],
  tax: [
    {
      title: 'Advance-tax instalment — Entity IN-01, due today',
      sev: 'high',
      meta: 'Direct Tax · computed by KPMG Manager · awaiting your sign-off',
      breakdown: [
        ['Instalment', 'Q3 advance tax'],
        ['Due', 'Today'],
        ['Status', 'Computed, awaiting approval'],
      ],
      steps: [
        'Review the computation',
        'Approve the payment',
        'Treasury executes the challan',
        'Acknowledgement filed to the tax repository',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'tax-return' },
    },
    {
      title: 'Notice NT/2026/0139 — due in 7 days, evidence incomplete',
      sev: 'high',
      meta: 'Notice tracker · owner: shared services (GCC)',
      breakdown: [
        ['Documents matched', '6 of 8'],
        ['Outstanding', '2 documents'],
        ['Response deadline', '7 days'],
      ],
      steps: [
        'Chase the 2 outstanding documents',
        'Review the AI-drafted response and cover letter',
        'Escalate to the CFO if evidence is still missing at D-3',
        'File the response and archive the trail',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-calendar', l3: 'filing-calendar' },
    },
    {
      title: 'ITC at risk ₹8.9 Cr — 3 non-filing vendors',
      sev: 'med',
      meta: 'GST · GSTR-2B reconciliation · current period',
      breakdown: [
        ['Vendors', '3 (non-filers under GSTR-1)'],
        ['Share of ITC mismatch', '74%'],
        ['ITC at risk', '₹8.9 Cr'],
      ],
      steps: [
        'Confirm the mismatch with the functional lead',
        'Enrol the vendors in the compliance programme',
        'Hold payment on the tax portion until they file',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'gst-recon' },
    },
    {
      title: 'UK subsidiary ETR variance escalated',
      sev: 'med',
      meta: 'International Tax · escalated 2 days ago',
      breakdown: [
        ['ETR (actual)', '27.9%'],
        ['ETR (prior year)', '28.3%'],
        ['Provision true-up', '₹2.2 Cr'],
      ],
      steps: [
        'Request the ETR bridge from the international tax lead',
        'Review permanent and temporary differences',
        'Decide whether to brief external counsel',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-prov', l3: 'tax-provisioning' },
    },
    {
      title: 'GSTR-3B for 4 entities due on the 20th',
      sev: 'low',
      meta: 'GST · prepared by the tax CoE · 1 technical review pending',
      breakdown: [
        ['Entities', '4'],
        ['Prepared', '4 of 4'],
        ['Technical review', '1 pending'],
      ],
      steps: [
        'Complete the pending technical review',
        'Approve the returns',
        'File before the 20th and archive acknowledgements',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'gst-recon' },
    },
    {
      title: 'State GST refund delayed 45+ days',
      sev: 'low',
      meta: 'GST refunds · overdue',
      breakdown: [
        ['Delay', '45+ days'],
        ['Status', 'Interest claim being logged'],
      ],
      steps: [
        'Log the interest claim',
        'Follow up with the jurisdictional officer',
        'Track the refund in the refund dashboard',
      ],
      goTo: { view: 'domain', l1: 'tax-tower', l2: 'tax-calendar', l3: 'filing-calendar' },
    },
  ],
};
