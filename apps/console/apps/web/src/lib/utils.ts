import { type CxOptions, cx } from "class-variance-authority";
import { extendTailwindMerge } from "tailwind-merge";
const twMerge = extendTailwindMerge({
  extend: {
    theme: { text: ["2xs", "3xs", "4xs", "5xs"] },
    classGroups: {
      "bg-image": [{ bg: ["composer-seam-below", "composer-seam-above"] }],
    },
  },
});
export function cn(...inputs: CxOptions) {
  return twMerge(cx(inputs));
}
export function isMacPlatform(platform: string) {
  return /mac|iphone|ipad/i.test(platform);
}
export function isWindowsPlatform(platform: string) {
  return /^win(dows)?/i.test(platform);
}
export function normalizeSearchText(value: string) {
  return value
    .normalize("NFKD")
    .replace(/\p{M}/gu, "")
    .toLowerCase()
    .replace(/\s+/g, " ")
    .trim();
}
