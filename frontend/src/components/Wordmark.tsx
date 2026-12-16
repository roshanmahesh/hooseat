import { LogoMark } from "./icons";

export function Wordmark({ light = false }: { light?: boolean }) {
  return (
    <span className="inline-flex items-center gap-2">
      <LogoMark className="size-8" />
      <span className={`text-lg font-extrabold tracking-tight ${light ? "text-white" : "text-navy-900"}`}>
        Hoo<span className="text-orange-500">Seat</span>
      </span>
    </span>
  );
}
