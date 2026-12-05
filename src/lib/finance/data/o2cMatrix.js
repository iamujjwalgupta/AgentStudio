export const O2C_PHASES = [
  {
    id: 'customer-pricing',
    name: 'Customer, Pricing & Promising Strategies',
    columnIds: ['2.1', '2.2', '2.3'],
  },
  {
    id: 'quote-contract-order',
    name: 'Quote, Contract & Order Fulfilment',
    columnIds: ['2.4', '2.5', '2.6'],
  },
  {
    id: 'subscription-mgmt',
    name: 'Subscription Management',
    columnIds: ['2.7'],
  },
  {
    id: 'invoice-to-cash',
    name: 'Invoice to Cash',
    columnIds: ['2.8', '2.9', '2.10', '2.11', '2.12'],
  },
  {
    id: 'period-end-close',
    name: 'Period End Close & Reporting',
    columnIds: ['2.13'],
  },
  {
    id: 'process-governance',
    name: 'Process Governance',
    columnIds: ['2.14', '2.15', '2.16'],
  },
];

export const O2C_MATRIX_COLUMNS = [
  {
    code: '2.1',
    name: 'Setup Customer Master Data & Credit',
    assetCount: 0,
    phase: 'Customer, Pricing & Promising Strategies',
    subProcessId: 'o2c-credit',
    items: [
      { code: '2.1.1', name: 'Establish Methodology & Customer Credit Limits', badge: null, isCfoInput: false },
      { code: '2.1.2', name: 'Process New Customer Credit Application', badge: null, isCfoInput: true },
      { code: '2.1.3', name: 'Setup Customer Financial Master Data', badge: null, isCfoInput: true },
      { code: '2.1.4', name: 'Perform Periodic Credit Review', badge: null, isCfoInput: true },
    ],
  },
  {
    code: '2.2',
    name: 'Pricing Strategy',
    assetCount: 0,
    phase: 'Customer, Pricing & Promising Strategies',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.2.1', name: 'Determine Pricing Strategies', badge: null, isCfoInput: false },
      { code: '2.2.2', name: 'Execute Pricing Strategies', badge: null, isCfoInput: false },
      { code: '2.2.3', name: 'Monitor Pricing Strategies', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.3',
    name: 'Sales Order Promising Strategy',
    assetCount: 0,
    phase: 'Customer, Pricing & Promising Strategies',
    subProcessId: 'o2c-order',
    items: [
      { code: '2.3.1', name: 'Determine Sales Order Promising Strategies', badge: null, isCfoInput: false },
      { code: '2.3.2', name: 'Implement Sales Order Promising Strategies', badge: null, isCfoInput: true },
      { code: '2.3.3', name: 'Monitor Sales Order Promising Strategies', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.4',
    name: 'Quote Management',
    assetCount: 0,
    phase: 'Quote, Contract & Order Fulfilment',
    subProcessId: 'o2c-order',
    items: [
      { code: '2.4.1', name: 'Create / Revise / Manage Quote', badge: null, isCfoInput: false },
      { code: '2.4.2', name: 'Manage Deals', badge: null, isCfoInput: false },
      { code: '2.4.3', name: 'Collaborate & Present Quote', badge: null, isCfoInput: false },
      { code: '2.4.4', name: 'Review, Approve & Distribute Quote', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.5',
    name: 'Customer Contract Lifecycle Management',
    assetCount: 0,
    phase: 'Quote, Contract & Order Fulfilment',
    subProcessId: 'o2c-master',
    items: [
      { code: '2.5.1', name: 'Establish Customer Contract Portfolio Management', badge: null, isCfoInput: false },
      { code: '2.5.2', name: 'Manage Customer Contract', badge: null, isCfoInput: false },
      { code: '2.5.3', name: 'Negotiate, Approve & Sign Customer Contract', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.6',
    name: 'Order & Fulfilment Management',
    assetCount: 0,
    phase: 'Quote, Contract & Order Fulfilment',
    subProcessId: 'o2c-order',
    items: [
      { code: '2.6.1', name: 'Receive, Enter & Validate Order', badge: null, isCfoInput: true },
      { code: '2.6.2', name: 'Check Credit Availability', badge: null, isCfoInput: true },
      { code: '2.6.3', name: 'Confirm Inventory/ Out of Stock', badge: null, isCfoInput: false },
      { code: '2.6.4', name: 'Confirm Order Fulfilment / Manage Lifecycle', badge: null, isCfoInput: true },
      { code: '2.6.5', name: 'Process Change Orders', badge: null, isCfoInput: true },
      { code: '2.6.6', name: 'Create & Manage Install Base', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.7',
    name: 'Subscription Management',
    assetCount: 0,
    phase: 'Subscription Management',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.7.1', name: 'Execute Contract & Activate Subscription', badge: null, isCfoInput: false },
      { code: '2.7.2', name: 'Manage Subscription', badge: null, isCfoInput: false },
      { code: '2.7.3', name: 'Convert Contract to Evergreen Subscription', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.8',
    name: 'Billing Management',
    assetCount: 0,
    phase: 'Invoice to Cash',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.8.1', name: 'Manage Billing & Payment Methods', badge: null, isCfoInput: false },
      { code: '2.8.2', name: 'Generate, Review & Approve Invoice', badge: null, isCfoInput: true },
      { code: '2.8.3', name: 'Distribute Invoice', badge: null, isCfoInput: true },
      { code: '2.8.4', name: 'Generate & Distribute Statements', badge: null, isCfoInput: false },
      { code: '2.8.5', name: 'Manage Loyalty Programs, Incentives & Commissions', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.9',
    name: 'Revenue Recognition',
    assetCount: 0,
    phase: 'Invoice to Cash',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.9.1', name: 'Define Standalone Selling Price (SSP) Stratification', badge: null, isCfoInput: false },
      { code: '2.9.2', name: 'Perform Revenue Recognition', badge: null, isCfoInput: true },
      { code: '2.9.3', name: 'Manage Revenue Recognition', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.10',
    name: 'Customer Inquiry & Dispute',
    assetCount: 0,
    phase: 'Invoice to Cash',
    subProcessId: 'o2c-deductions',
    items: [
      { code: '2.10.1', name: 'Manage Customer Service Inquiries & Orders', badge: null, isCfoInput: false },
      { code: '2.10.2', name: 'Manage Customer Disputes', badge: null, isCfoInput: true },
      { code: '2.10.3', name: 'Process Returns, Adjustments, Warranty Claims', badge: null, isCfoInput: true },
      { code: '2.10.4', name: 'Process Charge Backs & Write-offs', badge: null, isCfoInput: true },
    ],
  },
  {
    code: '2.11',
    name: 'Cash Applications',
    assetCount: 0,
    phase: 'Invoice to Cash',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.11.1', name: 'Process Payments & Apply Receipts', badge: null, isCfoInput: true },
      { code: '2.11.2', name: 'Process Direct Debit Payments', badge: null, isCfoInput: false },
      { code: '2.11.3', name: 'File Unapplied/Misapplied/Unidentified Payments', badge: null, isCfoInput: true },
      { code: '2.11.4', name: 'Validate & Record Deductions', badge: null, isCfoInput: false },
      { code: '2.11.5', name: 'Process Credit/Debit Memos', badge: null, isCfoInput: false },
      { code: '2.11.6', name: 'Manage Customer / Vendor Netting', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.12',
    name: 'Collections Management',
    assetCount: 0,
    phase: 'Invoice to Cash',
    subProcessId: 'o2c-credit',
    items: [
      { code: '2.12.1', name: 'Define Collections Strategy', badge: null, isCfoInput: true },
      { code: '2.12.2', name: 'Perform Collection Activity', badge: null, isCfoInput: true },
      { code: '2.12.3', name: 'Perform Escalation & Follow-up', badge: null, isCfoInput: true },
      { code: '2.12.4', name: 'Calculate Penalties on Past Due Collections', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.13',
    name: 'Period End Close',
    assetCount: 0,
    phase: 'Period End Close & Reporting',
    subProcessId: 'o2c-billing',
    items: [
      { code: '2.13.1', name: 'File Bank Transactions', badge: null, isCfoInput: false },
      { code: '2.13.2', name: 'Close AR Subledger & File with GL', badge: null, isCfoInput: true },
      { code: '2.13.3', name: 'Close Revenue Subledger & File with GL', badge: null, isCfoInput: true },
      { code: '2.13.4', name: 'Prepare Bad Debt & Other Period End Accruals', badge: null, isCfoInput: true },
    ],
  },
  {
    code: '2.14',
    name: 'Reporting & Analytics',
    assetCount: 0,
    phase: 'Process Governance',
    subProcessId: 'o2c-credit',
    items: [
      { code: '2.14.1', name: 'Perform AR, Revenue & Aging Analysis', badge: null, isCfoInput: true },
      { code: '2.14.2', name: 'Prepare Revenue Forecasting & Analysis', badge: null, isCfoInput: false },
      { code: '2.14.3', name: 'Perform Customer Risk & Credit Analysis', badge: null, isCfoInput: false },
      { code: '2.14.4', name: 'Collect & Analyze Voice of Customer Data', badge: null, isCfoInput: false },
      { code: '2.14.5', name: 'Prepare KPI Reporting & Analytics', badge: null, isCfoInput: true },
    ],
  },
  {
    code: '2.15',
    name: 'Manage Process',
    assetCount: 0,
    phase: 'Process Governance',
    subProcessId: 'o2c-master',
    items: [
      { code: '2.15.1', name: 'Maintain Policies, Procedures, & Templates', badge: null, isCfoInput: false },
      { code: '2.15.2', name: 'Maintain Internal Controls', badge: null, isCfoInput: false },
      { code: '2.15.3', name: 'Maintain Delegation of Authority - Credit Approval', badge: null, isCfoInput: false },
      { code: '2.15.4', name: 'Manage Process Efficiency & Effectiveness', badge: null, isCfoInput: false },
      { code: '2.15.5', name: 'Enhance Business Partner/ Employee Experience', badge: null, isCfoInput: false },
      { code: '2.15.6', name: 'Archive & Maintain Records', badge: null, isCfoInput: false },
    ],
  },
  {
    code: '2.16',
    name: 'System Governance',
    assetCount: 0,
    phase: 'Process Governance',
    subProcessId: 'o2c-master',
    items: [
      { code: '2.16.1', name: 'Maintain Customer Master Data', badge: null, isCfoInput: false },
      { code: '2.16.2', name: 'Maintain Application Configuration & Security', badge: null, isCfoInput: false },
      { code: '2.16.3', name: 'Manage Application Releases & Upgrades', badge: null, isCfoInput: false },
      { code: '2.16.4', name: 'Maintain Reports', badge: null, isCfoInput: false },
      { code: '2.16.5', name: 'Manage Interfaces', badge: null, isCfoInput: false },
      { code: '2.16.6', name: 'Maintain Process Automation & Digital Labor', badge: null, isCfoInput: false },
    ],
  },
];

export const O2C_APPLICATION_TILES = {
  // Collections Management
  '2.12': {
    title: 'Collections Management & Autonomous Dunning',
    subProcessId: 'o2c-credit',
    l3Id: 'collections-dunning',
    flagship: true,
    assetsCount: 0,
    description: 'Dynamic customer risk scoring, propensity-to-pay prediction, automated tiered dunning outreach, and dispute escalation.',
    applicationTiles: []
  },
  // Cash Application
  '2.11': {
    title: 'Cash Applications & Remittance Matching',
    subProcessId: 'o2c-billing',
    l3Id: 'cash-application',
    flagship: true,
    assetsCount: 0,
    description: 'Autonomous bank lockbox statement ingestion, check & wire remittance OCR, invoice-level clearing, and short-payment categorization.',
    applicationTiles: []
  },
  // Billing & Invoicing
  '2.8': {
    title: 'Billing & Invoice Generation',
    subProcessId: 'o2c-billing',
    l3Id: 'invoice-generation',
    flagship: false,
    assetsCount: 0,
    description: 'Multi-channel invoice dispatch, e-invoicing compliance (GSTN / PEPPOL), milestone billing, and customer statement self-service.',
    applicationTiles: []
  },
  // Customer Credit & Master Data
  '2.1': {
    title: 'Customer Master Data & Credit Management',
    subProcessId: 'o2c-credit',
    l3Id: 'credit-risk',
    flagship: false,
    assetsCount: 0,
    description: 'Automated KYC verification, GSTN/PAN validation, entity deduplication, and credit limit governance.',
    applicationTiles: []
  },
  // Order Fulfilment
  '2.6': {
    title: 'Order & Fulfilment Management',
    subProcessId: 'o2c-order',
    l3Id: 'order-processing',
    flagship: false,
    assetsCount: 0,
    description: 'Sales order entry digitisation, credit hold checking, inventory ATP allocation, and change order processing.',
    applicationTiles: []
  },
  // Reporting & Analytics
  '2.14': {
    title: 'AR Reporting & Analytics Intelligence',
    subProcessId: 'o2c-credit',
    l3Id: 'collections-dunning',
    flagship: false,
    assetsCount: 0,
    description: 'Real-time aging analysis, revenue forecasting, DSO driver bridges, and working capital scenario modeling.',
    applicationTiles: []
  }
};

