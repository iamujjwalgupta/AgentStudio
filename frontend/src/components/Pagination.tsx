// Page numbers with ellipses and a page-size picker: a port of the Next.js app's
// src/components/Pagination.tsx, with the same classes (globals.css).

type Props = {
  currentPage: number;
  totalItems: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange?: (pageSize: number) => void;
  pageSizeOptions?: number[];
  itemLabel?: string;
  itemLabelPlural?: string;
};

export function Pagination({
  currentPage,
  totalItems,
  pageSize,
  onPageChange,
  onPageSizeChange,
  pageSizeOptions = [10, 25, 50, 100],
  itemLabel = "item",
  itemLabelPlural = "items",
}: Props) {
  if (totalItems <= 0) return null;
  const totalPages = Math.max(1, Math.ceil(totalItems / pageSize));
  const page = Math.min(Math.max(1, currentPage), totalPages);
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(page * pageSize, totalItems);

  const pages: (number | "gap")[] = [];
  if (totalPages <= 7) {
    for (let i = 1; i <= totalPages; i++) pages.push(i);
  } else {
    pages.push(1);
    if (page > 3) pages.push("gap");
    for (let i = Math.max(2, page - 1); i <= Math.min(totalPages - 1, page + 1); i++) pages.push(i);
    if (page < totalPages - 2) pages.push("gap");
    pages.push(totalPages);
  }

  return (
    <div className="pagination-wrap" role="navigation" aria-label="Pagination">
      <div className="pagination-summary">
        Showing <strong>{from}</strong>–<strong>{to}</strong> of <strong>{totalItems}</strong>{" "}
        {totalItems === 1 ? itemLabel : itemLabelPlural}
      </div>
      <div className="pagination-controls">
        {onPageSizeChange && (
          <div className="pagination-size">
            <span className="dim">Per page:</span>
            <select className="select-sm" value={pageSize} onChange={(e) => onPageSizeChange(Number(e.target.value))} aria-label="Items per page">
              {pageSizeOptions.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </div>
        )}
        <div className="pagination-nav">
          <button type="button" className="page-btn" disabled={page <= 1} onClick={() => onPageChange(page - 1)} aria-label="Previous page">
            ‹
          </button>
          {pages.map((p, i) =>
            p === "gap" ? (
              <span key={`gap-${i}`} className="page-ellipsis">
                …
              </span>
            ) : (
              <button
                key={p}
                type="button"
                className={`page-btn ${p === page ? "active" : ""}`}
                onClick={() => onPageChange(p)}
                aria-current={p === page ? "page" : undefined}
                aria-label={`Page ${p}`}
              >
                {p}
              </button>
            ),
          )}
          <button type="button" className="page-btn" disabled={page >= totalPages} onClick={() => onPageChange(page + 1)} aria-label="Next page">
            ›
          </button>
        </div>
      </div>
    </div>
  );
}
