/**
 * Library agents built from the use-case repository (scripts/usecase-library)
 * carry where they came from in agents.catalog. One agent can stand for several
 * rows that describe the same process for different clients, systems or
 * channels; every distinct value of every column is kept, each tagged with the
 * S.No of the row(s) it came from, and the rows themselves are kept verbatim.
 */

/** One distinct value of a column, and the source rows (by S.No) that hold it. */
export type CatalogValue = { text: string; from: number[] };

/** A column of the source sheet, in sheet order, with its merged values. */
export type CatalogField = { key: string; label: string; values: CatalogValue[] };

export type CatalogCompany = {
  name: string;
  /** The anonymised description the sheet gives alongside the name. */
  alias: string[];
  /** A path under /public, or null when there is no logo and the name is shown instead. */
  logo: string | null;
  from: number[];
};

/** A source row exactly as the sheet has it, every column included. */
export type CatalogSource = {
  sNo: number;
  company: string;
  useCase: string;
  record: Record<string, string | number>;
};

export type AgentCatalog = {
  version: 1;
  /** AGT-<domain>-<nnn>-<version>, per the sheet's AgentID Instructions. */
  agentCode: string;
  sourceFile: string;
  sheet: string;
  companies: CatalogCompany[];
  fields: CatalogField[];
  sources: CatalogSource[];
  /** Present when this agent stands for two or more rows. */
  merge: null | { rule: string; approved: string };
};

/** The fields the Use case tab leads with, in the order the catalogue lists them. */
export const CATALOG_HEADLINE: { key: string; label: string }[] = [
  { key: "industry", label: "Industry / Sector" },
  { key: "mainFunction", label: "Main Function" },
  { key: "valueChain", label: "Value Chain" },
  { key: "subFunction", label: "Sub Function" },
  { key: "persona", label: "User Persona" },
  { key: "useCaseName", label: "Use Case Name" },
  { key: "aiSolutionDetails", label: "AI Solution Details" },
  { key: "archetype", label: "Archetype" },
  { key: "platformIntegrations", label: "Platform Integrations" },
  { key: "themes", label: "Themes" },
  { key: "aiAgentFeatures", label: "AI Agent Features" },
];

/** Shown as company logos rather than as fields. */
export const CATALOG_COMPANY_KEYS = ["company", "clientAlias"];

/** Fields whose values are short tags, shown as chips rather than prose. */
export const CATALOG_TAG_KEYS = new Set([
  "industry", "mainFunction", "valueChain", "subFunction", "persona", "archetype",
  "platformIntegrations", "themes", "technology", "techStack", "autonomy", "dataSensitivity", "status",
]);

export function catalogField(c: AgentCatalog | null | undefined, key: string): CatalogField | undefined {
  return c?.fields?.find((f) => f.key === key);
}

/** The companies behind a set of source rows, for attributing a value. */
export function companiesFor(c: AgentCatalog, from: number[]): CatalogCompany[] {
  return c.companies.filter((co) => co.from.some((n) => from.includes(n)));
}

/** The small part of a catalog the Agents list needs per row. */
export type CatalogBadge = { name: string; logo: string | null };
