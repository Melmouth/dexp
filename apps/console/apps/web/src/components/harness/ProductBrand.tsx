import logoUrl from "../../harness-mode/assets/mc2i-companion.svg?url";

/** Exact supplied mc2i companion mark, shared by navigation and welcome. */
export function BrandMark({
  className = "",
  size = 32,
  decorative = true,
}: {
  className?: string;
  size?: number;
  decorative?: boolean;
}) {
  return (
    <img
      src={logoUrl}
      className={`brand-logo ${className}`}
      width={size}
      height={size}
      alt={decorative ? "" : "mc2i"}
      draggable={false}
    />
  );
}

export function ProductBrand() {
  return (
    <span className="brand">
      <BrandMark />
      <span className="brand-label">
        <span>Data Explorer</span>
        <small>mc2i</small>
      </span>
    </span>
  );
}
