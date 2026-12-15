export const METRICS = {
  cash_position: { label: 'Cash & Liquidity Position', unit: '₹ Cr', category: 'liquidity', base: 1315, vol: 55, better: 'up' },
  ccc: { label: 'Cash Conversion Cycle', unit: 'days', category: 'liquidity', base: 46, vol: 2.5, better: 'down' },
  fcf: { label: 'Free Cash Flow (rolling)', unit: '₹ Cr', category: 'liquidity', base: 310, vol: 22, better: 'up' },
  ebitda_margin: { label: 'EBITDA Margin (%)', unit: '%', category: 'growth', base: 14.2, vol: 0.5, better: 'up' },
  ebitda_growth: { label: 'EBITDA Growth', unit: '% YoY', category: 'growth', base: 9.6, vol: 0.7, better: 'up' },
  revenue_growth: { label: 'Revenue Growth', unit: '% YoY', category: 'growth', base: 8.4, vol: 0.6, better: 'up' },
  roce: { label: 'Return on Capital Employed (ROCE)', unit: '%', category: 'growth', base: 12.6, vol: 0.4, better: 'up' },
  forecast_accuracy: { label: 'Forecast Accuracy', unit: '%', category: 'risk', base: 84, vol: 1.6, better: 'up' },
  control_exceptions: { label: 'Control Exceptions (open)', unit: '', category: 'risk', base: 16, vol: 3, better: 'down' },
  cost_to_serve: { label: 'Cost-to-Serve Finance', unit: '% rev', category: 'cost', base: 1.4, vol: 0.06, better: 'down' },
  mfg_cost_variance: { label: 'Manufacturing Cost Variance', unit: '%', category: 'cost', base: 2.1, vol: 0.25, better: 'down' },
  close_cycle_days: { label: 'Month-End Close Cycle Time', unit: 'days', category: 'risk', base: 6.2, vol: 0.4, better: 'down' },
  je_backlog: { label: 'Journal Entry Backlog', unit: '', category: 'risk', base: 38, vol: 5, better: 'down' },
  statutory_status: { label: 'On-Time Tax Filing Rate', unit: '%', category: 'risk', base: 94, vol: 1, better: 'up' },
  ic_mismatch: { label: 'Intercompany Mismatches', unit: '', category: 'risk', base: 27, vol: 4, better: 'down' },
  budget_accuracy: { label: 'Budget Accuracy', unit: '%', category: 'growth', base: 96.2, vol: 0.4, better: 'up' },
  ebitda: { label: 'EBITDA (rolling 12 months)', unit: '₹ Cr', category: 'growth', base: 710, vol: 25, better: 'up' },
  invoice_backlog: { label: 'Invoice Backlog', unit: '', category: 'cost', base: 1240, vol: 90, better: 'down' },
  touchless_pct: { label: '% Touchless Invoices', unit: '%', category: 'cost', base: 42, vol: 2, better: 'up', target: '60–75%' },
  exception_queue: { label: 'Exception Queue', unit: '', category: 'cost', base: 96, vol: 8, better: 'down' },
  sla_adherence: { label: 'SLA Adherence', unit: '%', category: 'cost', base: 89, vol: 1.2, better: 'up' },
  cash_13wk: { label: 'Cash Forecast Accuracy (13-week)', unit: '%', category: 'liquidity', base: 88, vol: 1.5, better: 'up' },
  fx_exposure: { label: 'Unhedged FX Exposure', unit: '$ M', category: 'risk', base: 18, vol: 2, better: 'down' },
  funding_headroom: { label: 'Funding Headroom', unit: '₹ Cr', category: 'liquidity', base: 640, vol: 30, better: 'up' },
  covenant_status: { label: 'Covenant Headroom', unit: '%', category: 'risk', base: 34, vol: 2, better: 'up' },
  recon_completion: { label: 'Balance-Sheet Accounts Reconciled', unit: '%', category: 'risk', base: 87, vol: 2, better: 'up' },
  plan_cycle_days: { label: 'Annual Budget Cycle Time', unit: 'days', category: 'growth', base: 52, vol: 3, better: 'down' },
  // Tax Head
  tax_obligations: { label: 'Tax Obligations Open', unit: '', category: 'risk', base: 39, vol: 4, better: 'down' },
  open_notices: { label: 'Open Tax Notices', unit: '', category: 'risk', base: 4, vol: 1, better: 'down' },
  itc_at_risk: { label: 'ITC at Risk (vendor non-filing)', unit: '₹ Cr', category: 'liquidity', base: 8.9, vol: 0.8, better: 'down' },
  pr2b_match: { label: 'PR vs GSTR-2B Auto-Match', unit: '%', category: 'cost', base: 58, vol: 2.5, better: 'up' },
  group_etr: { label: 'Group Effective Tax Rate', unit: '%', category: 'growth', base: 32.7, vol: 0.6, better: 'down' },
  tax_sla: { label: 'Tax SLA Adherence', unit: '%', category: 'cost', base: 91, vol: 1.5, better: 'up' },
  // Transactional Ops: P2P and O2C KPIs from the "Unlocking greater efficiency for P2P"
  // and "Moving beyond O2C reconciliation" slides. target = the industry best practice
  // shown on the slide; current values are illustrative (the slides say "to be baselined").
  inv_processed_mtd: { label: 'Invoices Processed (MTD)', unit: '', category: 'cost', base: 47000, vol: 2600, better: 'up' },
  invoice_tat: { label: 'Invoice Processing TAT (receipt to posting)', unit: 'days', category: 'cost', base: 5.4, vol: 0.4, better: 'down', target: '< 3 days' },
  first_pass_yield: { label: 'First-Pass Yield (right first time)', unit: '%', category: 'cost', base: 73, vol: 2, better: 'up', target: '≥ 85%' },
  ocr_accuracy: { label: 'OCR Accuracy', unit: '%', category: 'cost', base: 81, vol: 1.5, better: 'up', target: '> 85%' },
  payment_on_time: { label: 'On-Time Payment', unit: '%', category: 'liquidity', base: 83, vol: 1.8, better: 'up', target: '≥ 90%' },
  offcycle_payments: { label: 'Ad-hoc / Off-Cycle Payments', unit: '% of runs', category: 'risk', base: 14, vol: 1.5, better: 'down', target: '< 10% of runs' },
  supplier_query_ratio: { label: 'Invoice-to-Supplier Query Ratio', unit: '%', category: 'cost', base: 7.5, vol: 0.6, better: 'down', target: '< 5%' },
  supplier_query_tat: { label: 'Supplier Query Management TAT', unit: 'days', category: 'cost', base: 4.2, vol: 0.4, better: 'down', target: '≤ 3 days' },
  grir_ageing: { label: 'GR/IR Ageing > 30 Days', unit: '%', category: 'risk', base: 17, vol: 1.5, better: 'down', target: '< 10%' },
  inv_accounting_accuracy: { label: 'Invoice Accounting Accuracy (GL, cost centre)', unit: '%', category: 'risk', base: 86, vol: 1.2, better: 'up', target: '≥ 90%' },
  tax_payment_accuracy: { label: 'Tax Payment Accuracy (GST, TDS)', unit: '%', category: 'risk', base: 97.5, vol: 0.5, better: 'up', target: '100%' },
  duplicate_payments: { label: 'Duplicate Payments Released', unit: '%', category: 'risk', base: 1.8, vol: 0.2, better: 'down', target: '< 1%' },
  revenue_close_wd: { label: 'Revenue Closure', unit: '', category: 'growth', base: 4, vol: 0.4, better: 'down', display: 'WD +4', target: 'WD +2' },
  receivables_close_wd: { label: 'Receivables Closure', unit: '', category: 'liquidity', base: 5.5, vol: 0.4, better: 'down', display: 'WD +5/6', target: 'WD +5/6' },
  interface_fallouts: { label: 'OMS–SAP Interface Fallouts', unit: '% / month', category: 'cost', base: 0.9, vol: 0.1, better: 'down', target: '< 0.5% / month' },
  customer_recon_completion: { label: 'Customer Reconciliation Completion', unit: '%', category: 'risk', base: 92, vol: 1.5, better: 'up', target: '100% (quarterly)' },
  revenue_leakage: { label: 'Revenue Leakage (partner charges)', unit: '%', category: 'growth', base: 0.8, vol: 0.08, better: 'down', target: '< 0.5%' },
  open_tickets: { label: 'Open Reconciliation Tickets', unit: '', category: 'cost', base: 248, vol: 18, better: 'down' },
  tickets_under_30: { label: 'Open Tickets Under 30 Days', unit: '%', category: 'cost', base: 62, vol: 3, better: 'up' },
  max_ticket_ageing: { label: 'Maximum Open-Ticket Ageing', unit: 'days', category: 'risk', base: 41, vol: 3, better: 'down', target: '< 45 days' },
  // Client KPI list (P2P and O2C). Current values are illustrative.
  early_pay_discount: { label: 'Early Payment Discount Capture', unit: '%', category: 'liquidity', base: 36, vol: 2.5, better: 'up' },
  revenue_ytd: { label: 'Revenue (YTD)', unit: '₹ Cr', category: 'growth', base: 2860, vol: 90, better: 'up' },
  avg_tariff: { label: 'Average Tariff Realisation', unit: '₹/kWh', category: 'growth', base: 4.6, vol: 0.12, better: 'up' },
  dso: { label: 'Days Sales Outstanding (DSO)', unit: 'days', category: 'liquidity', base: 54, vol: 2, better: 'down' },
  overdue_receivables: { label: 'Overdue Receivables', unit: '₹ Cr', category: 'liquidity', base: 186, vol: 12, better: 'down' },
  dispute_timeliness: { label: 'Dispute Resolution Timeliness', unit: '% within SLA', category: 'risk', base: 78, vol: 2.5, better: 'up' },
  e_receipt_rate: { label: 'Electronic Receipt Rate', unit: '%', category: 'cost', base: 93, vol: 1, better: 'up' },
  // Client KPI list (R2R). Current values are illustrative.
  open_recon_items: { label: 'Open Reconciliation Items', unit: '', category: 'risk', base: 312, vol: 20, better: 'down' },
  manual_je: { label: 'Manual Journal Entries', unit: '% of entries', category: 'risk', base: 28, vol: 1.5, better: 'down' },
  fa_cap_timeliness: { label: 'Fixed Asset Capitalization Timeliness', unit: '% within 30 days', category: 'risk', base: 71, vol: 2.5, better: 'up' },
  fa_register_accuracy: { label: 'Fixed Asset Register Accuracy', unit: '%', category: 'risk', base: 95.5, vol: 0.5, better: 'up' },
  physical_verification: { label: 'Physical Verification Compliance', unit: '%', category: 'risk', base: 82, vol: 2, better: 'up' },
  asset_retirement: { label: 'Asset Retirement Processing Timeliness', unit: '% within 30 days', category: 'cost', base: 66, vol: 3, better: 'up' },
  depreciation_accuracy: { label: 'Depreciation Accuracy', unit: '%', category: 'risk', base: 98.6, vol: 0.3, better: 'up' },
  cwip_conversion: { label: 'CWIP Conversion Rate', unit: '% capitalised (QTD)', category: 'growth', base: 44, vol: 3, better: 'up' },
  unrecorded_assets: { label: 'Unrecorded Asset Identification Rate', unit: '% of verified', category: 'risk', base: 2.6, vol: 0.3, better: 'down' },
  fa_recon_completion: { label: 'Fixed Asset Reconciliation Completion', unit: '%', category: 'risk', base: 90, vol: 1.5, better: 'up' },
  // Client KPI list (Treasury & Cash Management). Current values are illustrative and
  // tie together: OCF 585 − capex 275 = FCF 310; liquidity = cash 1,315 + undrawn 640;
  // net debt 1,405 / EBITDA 710 = 1.98x; DSCR = CFADS 520 / debt service 321 = 1.62x.
  operating_cash_flow: { label: 'Operating Cash Flow (rolling 12 months)', unit: '₹ Cr', category: 'liquidity', base: 585, vol: 30, better: 'up' },
  net_liquidity: { label: 'Total Net Available Liquidity', unit: '₹ Cr', category: 'liquidity', base: 1955, vol: 60, better: 'up' },
  cfads: { label: 'Cash Flow Available for Debt Service (CFADS)', unit: '₹ Cr', category: 'liquidity', base: 520, vol: 25, better: 'up' },
  dscr: { label: 'Debt Service Coverage Ratio (DSCR)', unit: 'x', category: 'risk', base: 1.62, vol: 0.05, better: 'up', display: '1.62' },
  net_debt_ebitda: { label: 'Net Debt / EBITDA', unit: 'x', category: 'risk', base: 1.98, vol: 0.06, better: 'down', display: '1.98' },
  liquidity_coverage: { label: 'Liquidity Coverage (vs 12-month outflows)', unit: 'x', category: 'liquidity', base: 1.35, vol: 0.04, better: 'up', display: '1.35' },
  debt_service_timeliness: { label: 'Timely Debt Servicing', unit: '% paid on due date', category: 'risk', base: 100, vol: 0.3, better: 'up' },
  borrowing_cost: { label: 'Borrowing Cost Efficiency', unit: '% weighted avg cost', category: 'cost', base: 8.2, vol: 0.1, better: 'down' },
  covenant_compliance: { label: 'Covenant Compliance', unit: 'covenants met', category: 'risk', base: 11, vol: 0.3, better: 'up', display: '11 / 11' },
  // Client KPI list (Renewable Energy Operations). Illustrative; they tie together:
  // ~5.0 GW average operating capacity × 24.8% CUF × 8,760 h ≈ 10,870 MU a year.
  capacity_change: { label: 'Change in Operational Capacity', unit: 'MW (YTD)', category: 'growth', base: 450, vol: 30, better: 'up', display: '+450' },
  annual_generation: { label: 'Annual Energy Generation', unit: 'MU (rolling 12 months)', category: 'growth', base: 10870, vol: 220, better: 'up' },
  cuf: { label: 'Capacity Utilisation Factor (CUF)', unit: '%', category: 'cost', base: 24.8, vol: 0.6, better: 'up' },
  gen_vs_ppa: { label: 'Actual Generation vs PPA Requirement', unit: '% of contracted', category: 'risk', base: 97.4, vol: 0.8, better: 'up' },
};

export const METRIC_LINKS = {
  revenue_growth: { view: 'challenges' },
  ebitda_growth: { view: 'drilldown', metric: 'ebitda_growth' },
  roce: { view: 'challenges' },
  budget_accuracy: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-plan', l3: 'annual-budget' },
  ebitda: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
  ebitda_margin: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-analysis', l3: 'variance-analysis-fpna' },
  funding_headroom: { view: 'challenges' },
  covenant_status: { view: 'challenges' },
  ccc: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'cash-application' },
  fcf: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  cash_13wk: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  fx_exposure: { view: 'domain', l1: 'treasury-tower', l2: 'tre-risk', l3: 'fx-exposure-mgmt' },
  cost_to_serve: { view: 'drilldown', metric: 'cost_to_serve' },
  invoice_backlog: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  touchless_pct: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  exception_queue: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  sla_adherence: { view: 'domain', l1: 'p2p', l2: 'p2p-vendor', l3: 'vendor-query' },
  control_exceptions: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'journal-entries' },
  close_cycle_days: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'journal-entries' },
  je_backlog: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'journal-entries' },
  ic_mismatch: { view: 'domain', l1: 'r2r', l2: 'r2r-ic', l3: 'ic-recon' },
  statutory_status: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'tax-return' },
  mfg_cost_variance: { view: 'domain', l1: 'cost-tower', l2: 'cost-standard', l3: 'cost-variance' },
  cash_position: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  forecast_accuracy: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-plan', l3: 'rolling-forecast' },
  recon_completion: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'account-recon' },
  plan_cycle_days: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-plan', l3: 'annual-budget' },
  tax_obligations: { view: 'domain', l1: 'tax-tower', l2: 'tax-calendar', l3: 'filing-calendar' },
  open_notices: { view: 'domain', l1: 'tax-tower', l2: 'tax-calendar', l3: 'filing-calendar' },
  itc_at_risk: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'gst-recon' },
  pr2b_match: { view: 'domain', l1: 'tax-tower', l2: 'tax-direct', l3: 'gst-recon' },
  group_etr: { view: 'domain', l1: 'tax-tower', l2: 'tax-prov', l3: 'tax-provisioning' },
  tax_sla: { view: 'domain', l1: 'tax-tower', l2: 'tax-calendar', l3: 'filing-calendar' },
  inv_processed_mtd: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  invoice_tat: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  first_pass_yield: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  ocr_accuracy: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  payment_on_time: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
  offcycle_payments: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
  supplier_query_ratio: { view: 'domain', l1: 'p2p', l2: 'p2p-vendor', l3: 'vendor-query' },
  supplier_query_tat: { view: 'domain', l1: 'p2p', l2: 'p2p-vendor', l3: 'vendor-query' },
  grir_ageing: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'grn-recon' },
  inv_accounting_accuracy: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'invoice-processing' },
  tax_payment_accuracy: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
  duplicate_payments: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
  revenue_close_wd: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'invoice-generation' },
  receivables_close_wd: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'cash-application' },
  interface_fallouts: { view: 'domain', l1: 'o2c', l2: 'o2c-order', l3: 'order-processing' },
  customer_recon_completion: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'cash-application' },
  revenue_leakage: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
  open_tickets: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
  tickets_under_30: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
  max_ticket_ageing: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
  early_pay_discount: { view: 'domain', l1: 'p2p', l2: 'p2p-ap', l3: 'payment-processing' },
  revenue_ytd: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'invoice-generation' },
  avg_tariff: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'invoice-generation' },
  dso: { view: 'domain', l1: 'o2c', l2: 'o2c-credit', l3: 'collections-dunning' },
  overdue_receivables: { view: 'domain', l1: 'o2c', l2: 'o2c-credit', l3: 'collections-dunning' },
  dispute_timeliness: { view: 'domain', l1: 'o2c', l2: 'o2c-deductions', l3: 'deductions-mgmt' },
  e_receipt_rate: { view: 'domain', l1: 'o2c', l2: 'o2c-billing', l3: 'cash-application' },
  open_recon_items: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'account-recon' },
  manual_je: { view: 'domain', l1: 'r2r', l2: 'r2r-close', l3: 'journal-entries' },
  fa_cap_timeliness: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  fa_register_accuracy: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  physical_verification: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  asset_retirement: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  depreciation_accuracy: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  cwip_conversion: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  unrecorded_assets: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  fa_recon_completion: { view: 'domain', l1: 'r2r', l2: 'r2r-fa', l3: 'asset-accounting' },
  operating_cash_flow: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  net_liquidity: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  cfads: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  dscr: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  net_debt_ebitda: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  liquidity_coverage: { view: 'domain', l1: 'treasury-tower', l2: 'tre-cash', l3: 'cash-forecasting' },
  debt_service_timeliness: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  borrowing_cost: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  covenant_compliance: { view: 'domain', l1: 'treasury-tower', l2: 'tre-debt', l3: 'debt-mgmt' },
  // No renewable-operations process in the value stream yet: these open the operational MIS.
  capacity_change: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
  annual_generation: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
  cuf: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
  gen_vs_ppa: { view: 'domain', l1: 'fpna-tower', l2: 'fpna-dash', l3: 'mgmt-dashboards' },
};

export const DRILLDOWN_METRICS = ['cost_to_serve', 'ebitda_growth'];

export const DRILLDOWN = {
  ebitda_growth: {
    title: 'EBITDA Growth — Driver Tree',
    metricVal: '9.6% YoY',
    note: 'Decomposed as revenue-growth contribution + margin-change contribution by segment, following standard FP&A EBITDA bridge logic.',
    dims: {
      'Business Unit': [
        { seg: 'Powertrain Components', share: '38%', growth: '6.5%', marginChg: '+40bps', level: 'green' },
        { seg: 'Industrial Equipment', share: '27%', growth: '11.2%', marginChg: '+90bps', level: 'green' },
        { seg: 'Consumer Appliances', share: '20%', growth: '4.1%', marginChg: '-60bps', level: 'red' },
        { seg: 'Aftermarket & Services', share: '15%', growth: '12.8%', marginChg: '+150bps', level: 'green' },
      ],
      'Geography': [
        { seg: 'Domestic (India)', share: '55%', growth: '9.8%', marginChg: '+30bps', level: 'green' },
        { seg: 'Exports — Americas', share: '18%', growth: '5.2%', marginChg: '+20bps', level: 'amber' },
        { seg: 'Exports — Europe', share: '15%', growth: '2.1%', marginChg: '-80bps', level: 'red' },
        { seg: 'Exports — APAC', share: '12%', growth: '14.6%', marginChg: '+60bps', level: 'green' },
      ],
      'Product Line': [
        { seg: 'Castings & Forgings', share: '34%', growth: '5.5%', marginChg: '+10bps', level: 'amber' },
        { seg: 'Precision Machined Parts', share: '29%', growth: '9.0%', marginChg: '+70bps', level: 'green' },
        { seg: 'Assemblies & Modules', share: '22%', growth: '10.5%', marginChg: '+50bps', level: 'green' },
        { seg: 'Tooling & Dies', share: '15%', growth: '-1.2%', marginChg: '-120bps', level: 'red' },
      ],
      'Service Line': [
        { seg: 'Product Sales', share: '82%', growth: '7.0%', marginChg: '+20bps', level: 'amber' },
        { seg: 'Spares & Aftermarket', share: '11%', growth: '15.0%', marginChg: '+180bps', level: 'green' },
        { seg: 'AMC / Service Contracts', share: '5%', growth: '18.0%', marginChg: '+140bps', level: 'green' },
        { seg: 'Engineering Services', share: '2%', growth: '6.0%', marginChg: '+30bps', level: 'amber' },
      ],
    },
    cols: ['Revenue Share', 'YoY Growth', 'Margin Change'],
  },
  cost_to_serve: {
    title: 'Cost-to-Serve — Driver Tree',
    metricVal: '1.4% of revenue (company avg)',
    note: 'Finance function cost allocated to each segment, divided by that segment\'s revenue — flags where transaction complexity or scale gaps drive up finance cost.',
    dims: {
      'Business Unit': [
        { seg: 'Powertrain Components', share: '₹1,900 Cr rev', growth: '₹24 Cr cost', marginChg: '1.26%', level: 'green' },
        { seg: 'Industrial Equipment', share: '₹1,350 Cr rev', growth: '₹17 Cr cost', marginChg: '1.26%', level: 'green' },
        { seg: 'Consumer Appliances', share: '₹1,000 Cr rev', growth: '₹17 Cr cost', marginChg: '1.70%', level: 'amber' },
        { seg: 'Aftermarket & Services', share: '₹750 Cr rev', growth: '₹15 Cr cost', marginChg: '2.00%', level: 'red' },
      ],
      'Geography': [
        { seg: 'Domestic (India)', share: '₹2,750 Cr rev', growth: '₹33 Cr cost', marginChg: '1.20%', level: 'green' },
        { seg: 'Exports — Americas', share: '₹900 Cr rev', growth: '₹14 Cr cost', marginChg: '1.56%', level: 'amber' },
        { seg: 'Exports — Europe', share: '₹750 Cr rev', growth: '₹14 Cr cost', marginChg: '1.87%', level: 'red' },
        { seg: 'Exports — APAC', share: '₹600 Cr rev', growth: '₹9 Cr cost', marginChg: '1.50%', level: 'amber' },
      ],
      'Product Line': [
        { seg: 'Castings & Forgings', share: '₹1,700 Cr rev', growth: '₹22 Cr cost', marginChg: '1.29%', level: 'green' },
        { seg: 'Precision Machined Parts', share: '₹1,450 Cr rev', growth: '₹18 Cr cost', marginChg: '1.24%', level: 'green' },
        { seg: 'Assemblies & Modules', share: '₹1,100 Cr rev', growth: '₹17 Cr cost', marginChg: '1.55%', level: 'amber' },
        { seg: 'Tooling & Dies', share: '₹750 Cr rev', growth: '₹13 Cr cost', marginChg: '1.73%', level: 'red' },
      ],
      'Service Line': [
        { seg: 'Product Sales', share: '₹4,100 Cr rev', growth: '₹49 Cr cost', marginChg: '1.20%', level: 'green' },
        { seg: 'Spares & Aftermarket', share: '₹550 Cr rev', growth: '₹12 Cr cost', marginChg: '2.18%', level: 'red' },
        { seg: 'AMC / Service Contracts', share: '₹250 Cr rev', growth: '₹6 Cr cost', marginChg: '2.40%', level: 'red' },
        { seg: 'Engineering Services', share: '₹100 Cr rev', growth: '₹3 Cr cost', marginChg: '3.00%', level: 'red' },
      ],
    },
    cols: ['Revenue', 'Finance Cost Allocated', 'Cost-to-Serve %'],
  },
};

export function seedFromString(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) {
    h = (h << 5) - h + s.charCodeAt(i);
    h |= 0;
  }
  return Math.abs(h) || 1;
}

export function mulberry32(seed) {
  return function () {
    let t = (seed += 0x6d2b79f5);
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

export function genSeries(key, base, vol, n = 12) {
  const rnd = mulberry32(seedFromString(key));
  let v = base - vol * 0.6;
  const out = [];
  for (let i = 0; i < n; i++) {
    v += (rnd() - 0.42) * vol * 0.35;
    out.push(v);
  }
  out[out.length - 1] = base;
  return out;
}

export function fmtNum(n) {
  if (Math.abs(n) >= 100) return Math.round(n).toLocaleString('en-IN');
  return (Math.round(n * 10) / 10).toString();
}

export function catColor(cat) {
  return (
    {
      liquidity: '#0091DA',
      growth: '#00338D',
      cost: '#483698',
      risk: '#E05206',
    }[cat] || '#7f8fa9'
  );
}

