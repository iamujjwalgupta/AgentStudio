export const P2P_PHASES = [
  {
    id: 's2c',
    name: 'Source to Contract',
    columnIds: ['5.1', '5.2', '5.3', '5.4', '5.5'],
  },
  {
    id: 'r2p',
    name: 'Requisition to Pay',
    columnIds: ['5.6', '5.7', '5.8', '5.9', '5.10', '5.11', '5.12'],
  },
];

export const P2P_MATRIX_COLUMNS = [
  {
    code: '5.1',
    name: 'Procurement Strategy',
    assetCount: 0,
    phase: 'Source to Contract',
    subProcessId: 'p2p-spend',
    items: [
      { code: '5.1.1', name: 'Define Strategic Objectives', badge: null, isCfoInput: false },
      { code: '5.1.2', name: 'Develop Operating Model', badge: null, isCfoInput: false },
      { code: '5.1.3', name: 'Define Governance & Stakeholder Management Strategy', badge: null, isCfoInput: false },
      { code: '5.1.4', name: 'Define People & Resourcing Strategy', badge: null, isCfoInput: false },
      { code: '5.1.5', name: 'Define Risk Management & Regulatory Compliance Strategy', badge: null, isCfoInput: false },
      { code: '5.1.6', name: 'Define Technology Strategy', badge: null, isCfoInput: false },
      { code: '5.1.7', name: 'Define Data Insights & Performance Management Strategy', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.2',
    name: 'Strategic Category Management',
    assetCount: 0,
    phase: 'Source to Contract',
    subProcessId: 'p2p-spend',
    items: [
      { code: '5.2.1', name: 'Define Category Portfolio Management & Segmentation', badge: null, isCfoInput: false },
      { code: '5.2.2', name: 'Build Business Alignment', badge: null, isCfoInput: false },
      { code: '5.2.3', name: 'Perform Category Analysis', badge: null, isCfoInput: false },
      { code: '5.2.4', name: 'Define Buying Channel', badge: null, isCfoInput: false },
      { code: '5.2.5', name: 'Develop & Execute Category Strategy', badge: null, isCfoInput: false },
      { code: '5.2.6', name: 'Govern & Manage Category', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.3',
    name: 'Supplier Relationship Management',
    assetCount: 0,
    phase: 'Source to Contract',
    subProcessId: 'p2p-vendor',
    items: [
      { code: '5.3.1', name: 'Define Supplier Portfolio Management & Segmentation', badge: null, isCfoInput: false },
      { code: '5.3.2', name: 'Certify & Develop Supplier', badge: null, isCfoInput: false },
      { code: '5.3.3', name: 'On-board Supplier & Setup Supplier Master Data', badge: null, isCfoInput: false, isHighlighted: true },
      { code: '5.3.4', name: 'Manage Supplier Performance & Risk', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.4',
    name: 'Strategic Sourcing',
    assetCount: 0,
    phase: 'Source to Contract',
    subProcessId: 'p2p-spend',
    items: [
      { code: '5.4.1', name: 'Identify Supplier Opportunity & Business Requirements', badge: null, isCfoInput: false },
      { code: '5.4.2', name: 'Develop Sourcing Strategy', badge: null, isCfoInput: false },
      { code: '5.4.3', name: 'Execute Sourcing Strategy', badge: null, isCfoInput: false, isHighlighted: true },
      { code: '5.4.4', name: 'Negotiate & Select Supplier', badge: null, isCfoInput: false },
      { code: '5.4.5', name: 'Author & Finalize Contract', badge: null, isCfoInput: false },
      { code: '5.4.6', name: 'Enable Supplier & Item Master / Catalog', badge: null, isCfoInput: false, isHighlighted: true },
    ],
  },
  {
    code: '5.5',
    name: 'Contract Lifecycle Management',
    assetCount: 0,
    phase: 'Source to Contract',
    subProcessId: 'p2p-vendor',
    items: [
      { code: '5.5.1', name: 'Establish Contract Portfolio Management', badge: null, isCfoInput: false },
      { code: '5.5.2', name: 'Manage T&Cs & Contract Templates', badge: null, isCfoInput: false },
      { code: '5.5.3', name: 'Manage Contract Compliance & Admin (incl. Master Data)', badge: null, isCfoInput: false },
      { code: '5.5.4', name: 'Close Out Contract', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.6',
    name: 'Requisitioning',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-po',
    items: [
      { code: '5.6.1', name: 'Create Requisition', badge: null, isCfoInput: false, isHighlighted: true },
      { code: '5.6.2', name: 'Review & Approve Requisition (incl. Budget Control)', badge: null, isCfoInput: false },
      { code: '5.6.3', name: 'Modify or Cancel Requisition', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.7',
    name: 'Purchasing',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-po',
    items: [
      { code: '5.7.1', name: 'Create Purchase Order', badge: null, isCfoInput: false },
      { code: '5.7.2', name: 'Review, Approve, & Distribute Purchase Order', badge: null, isCfoInput: false },
      { code: '5.7.3', name: 'Manage Purchase Order Lifecycle', badge: null, isCfoInput: false },
      { code: '5.7.4', name: 'Modify or Cancel Purchase Order', badge: null, isCfoInput: false },
      { code: '5.7.5', name: 'Expedite Order', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.8',
    name: 'Receiving',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-ap',
    items: [
      { code: '5.8.1', name: 'Receive Advanced Shipment Notice', badge: null, isCfoInput: false },
      { code: '5.8.2', name: 'Accept/Refuse & Record Receipt of Goods/Services', badge: null, isCfoInput: false },
      { code: '5.8.3', name: 'Research/Resolve Exceptions (Disputes, Warranty, Return)', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.9',
    name: 'Invoice Processing & Payment',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-ap',
    items: [
      { code: '5.9.1', name: 'Receive Invoices & Credit Notes (incl. Self Billing & Prepayments)', badge: null, isCfoInput: true },
      { code: '5.9.2', name: 'Validate, Approve, & Post Invoices / Credit Notes', badge: null, isCfoInput: true, isHighlighted: true },
      { code: '5.9.3', name: 'Generate Payments File & Release Payments', badge: null, isCfoInput: true },
      { code: '5.9.4', name: 'Perform Bank Reconciliations', badge: null, isCfoInput: true },
    ],
  },
  {
    code: '5.10',
    name: 'Purchasing/Payment Inquiries',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-vendor',
    items: [
      { code: '5.10.1', name: 'Manage Supplier Self-Service Portal', badge: null, isCfoInput: false },
      { code: '5.10.2', name: 'Support Requisition Inquiries', badge: null, isCfoInput: false },
      { code: '5.10.3', name: 'Support Purchase Order Inquiries', badge: null, isCfoInput: false },
      { code: '5.10.4', name: 'Manage Payment Inquiries & Exceptions', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.11',
    name: 'P-Card/T&E Card Administration',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-te',
    items: [
      { code: '5.11.1', name: 'Administer P-Cards / T&E Cards', badge: null, isCfoInput: false },
      { code: '5.11.2', name: 'Create & Submit Card Expense Report', badge: null, isCfoInput: false },
      { code: '5.11.3', name: 'Audit Card Expenses & Resolve Exceptions', badge: null, isCfoInput: false },
      { code: '5.11.4', name: 'Post Approved Card Expenses to AP Sub ledger', badge: null, isCfoInput: false },
      { code: '5.11.5', name: 'Modify or Close P-Cards/T&E Cards', badge: null, isCfoInput: false },
      { code: '5.11.6', name: 'Manage P-Card/T&E Card Provider Payment', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '5.12',
    name: 'Period End Close',
    assetCount: 0,
    phase: 'Requisition to Pay',
    subProcessId: 'p2p-ap',
    items: [
      { code: '5.12.1', name: 'Close AP Sub ledger & Reconcile with GL', badge: null, isCfoInput: true },
      { code: '5.12.2', name: 'Perform Reconciliations & Identify Adjustments', badge: null, isCfoInput: true },
      { code: '5.12.3', name: 'Prepare GRNI & Other Month End Accruals', badge: null, isCfoInput: true },
    ],
  },
];

// Map of matrix codes to application tiles and agents
export const P2P_APPLICATION_TILES = {
  // Accounts payable & invoice processing
  '5.9': {
    title: 'Invoice Processing & Payment',
    subProcessId: 'p2p-ap',
    l3Id: 'invoice-processing',
    flagship: true,
    assetsCount: 0,
    description: 'Autonomous multi-format invoice reading, 3-way matching, AI exception triage, and discount-optimized payment execution.',
    applicationTiles: []
  },
  // Bank Reconciliations (5.9.4)
  '5.9.4': {
    title: 'Perform Bank Reconciliations',
    subProcessId: 'p2p-ap',
    l3Id: 'invoice-processing',
    flagship: true,
    assetsCount: 0,
    description: 'Autonomous multi-bank statement parsing, rule and ML transaction matching, GL clearing, and discrepancy resolution.',
    applicationTiles: []
  },
  // Purchasing & PO
  '5.7': {
    title: 'Purchasing Operations & Order Management',
    subProcessId: 'p2p-po',
    l3Id: 'po-creation',
    flagship: false,
    assetsCount: 0,
    description: 'PO lifecycle generation, multi-tier approval routing, vendor transmission, and expedited order tracking.',
    applicationTiles: []
  },
  // Supplier Relationship Management
  '5.3': {
    title: 'Supplier Relationship Management',
    subProcessId: 'p2p-vendor',
    l3Id: 'vendor-onboarding',
    flagship: false,
    assetsCount: 0,
    description: 'Digital supplier onboarding, automated KYC & GST verification, performance risk scoring, and query resolution.',
    applicationTiles: []
  },
  // Receiving & GRN
  '5.8': {
    title: 'Goods & Services Receiving',
    subProcessId: 'p2p-ap',
    l3Id: 'grn-recon',
    flagship: false,
    assetsCount: 0,
    description: 'Digital advance shipping notices (ASN), mobile GRN capture, warehouse dock reconciliation, and exception logging.',
    applicationTiles: []
  },
  // Strategic Category & Spend
  '5.1': {
    title: 'Procurement Strategy & Analytics',
    subProcessId: 'p2p-spend',
    l3Id: 'spend-analytics',
    flagship: false,
    assetsCount: 0,
    description: 'Strategic procurement planning, taxonomy mapping, spend analytics, and operating model benchmarking.',
    applicationTiles: []
  },
  // P-Card & T&E
  '5.11': {
    title: 'P-Card & T&E Expense Administration',
    subProcessId: 'p2p-te',
    l3Id: 'te-processing',
    flagship: false,
    assetsCount: 0,
    description: 'Automated receipt OCR, expense policy compliance auditing, corporate card reconciliation, and sub-ledger posting.',
    applicationTiles: []
  },
  // Period End Close
  '5.12': {
    title: 'Period End AP Sub-Ledger Close',
    subProcessId: 'p2p-ap',
    l3Id: 'journal-entries',
    flagship: true,
    assetsCount: 0,
    description: 'Sub-ledger to general ledger reconciliation, GRNI accrual automation, and period-end close cut-off controls.',
    applicationTiles: []
  }
};

