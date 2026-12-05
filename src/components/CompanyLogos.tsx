import type { CatalogBadge } from "@/lib/catalog";

/**
 * The logos of the companies a library agent was built from. Logo only, as the
 * catalogue asks; the name is the tooltip and the alt text, and stands in as
 * text when a company has no logo file.
 */
export default function CompanyLogos({
  companies,
  size = "sm",
  max,
}: {
  companies: CatalogBadge[] | null | undefined;
  size?: "sm" | "md" | "lg";
  /** Show at most this many, then "+n". */
  max?: number;
}) {
  if (!companies?.length) return null;
  const shown = max ? companies.slice(0, max) : companies;
  const more = companies.length - shown.length;
  const all = companies.map((c) => c.name).join(", ");
  return (
    <span className={`co-logos co-${size}`} aria-label={`Companies: ${all}`} title={all}>
      {shown.map((c) =>
        c.logo ? (
          <span key={c.name} className="co-logo" title={c.name}>
            <img src={c.logo} alt={c.name} loading="lazy" />
          </span>
        ) : (
          <span key={c.name} className="co-logo co-noimg" title={c.name}>{c.name}</span>
        ),
      )}
      {more > 0 && <span className="co-more">+{more}</span>}
    </span>
  );
}
