/**
 * Outcome checks ("Did this happen?") are stored as approvals rows with
 * kind = 'outcome_check' (migration 0008). They are raised and answered only by the
 * Agent Studio Python app, which shares this database: answering one here as an
 * ordinary approval would carry out, or repeat, an action that may already have
 * happened. A database trigger refuses any write to them from this app; this keeps
 * them out of what this app reads, so it never lists, counts, decides or resumes them.
 *
 * Schema-tolerant: `kind` is read through to_jsonb, so the same SQL works on a database
 * that does not have the column yet (every row there is an ordinary approval).
 */
export function actionOnly(alias = "approvals"): string {
  return `coalesce(to_jsonb(${alias})->>'kind', 'action') = 'action'`;
}
