/** Shapes the agent page is given (src/lib/agent-list.ts in the Next.js app). */
export type TaxonomyRow = { industry: string | null; process: string | null; process_name: string | null; n: number };
export type SkillUsageRow = { skill_id: string; process: string | null; n: number };
