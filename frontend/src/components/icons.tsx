// Small inline icon set (24px grid, stroke-based) so the app ships no icon font.
import type { SVGProps } from "react";

type IconProps = SVGProps<SVGSVGElement>;

function Icon({ className = "size-5", children, ...rest }: IconProps) {
  return (
    <svg
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
      {...rest}
    >
      {children}
    </svg>
  );
}

export const OutletIcon = (p: IconProps) => (
  <Icon {...p}>
    <path d="M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0V8ZM12 17v5" />
  </Icon>
);
export const WindowIcon = (p: IconProps) => (
  <Icon {...p}>
    <rect x="4" y="3" width="16" height="18" rx="2" />
    <path d="M12 3v18M4 12h16" />
  </Icon>
);
export const QuietIcon = (p: IconProps) => (
  <Icon {...p}>
    <path d="M11 5 6 9H3v6h3l5 4V5ZM22 9l-6 6M16 9l6 6" />
  </Icon>
);

/** Brand mark: a stylised study chair. */
export function LogoMark({ className = "size-8" }: { className?: string }) {
  return (
    <svg viewBox="0 0 64 64" className={className} aria-hidden="true">
      <rect width="64" height="64" rx="14" fill="#232D4B" />
      <path d="M20 16h24a4 4 0 0 1 4 4v14H16V20a4 4 0 0 1 4-4z" fill="#E57200" />
      <rect x="12" y="34" width="40" height="8" rx="3" fill="#fff" />
      <rect x="17" y="42" width="5" height="10" rx="2" fill="#fff" />
      <rect x="42" y="42" width="5" height="10" rx="2" fill="#fff" />
    </svg>
  );
}
