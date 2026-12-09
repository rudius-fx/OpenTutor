import { ttlCache } from "@/lib/cache";
import { request } from "./client";

export interface FeatureFlags {
  loom: boolean;
  lector: boolean;
  cat_pretest: boolean;
  browser: boolean;
  vision: boolean;
  notion_export: boolean;
}

const FEATURE_FLAGS_CACHE_KEY = "feature_flags";
const FEATURE_FLAGS_TTL_MS = 60_000;
let inFlightFeatureFlags: Promise<FeatureFlags> | null = null;

export async function getFeatureFlags(): Promise<FeatureFlags> {
  const cached = ttlCache.get<FeatureFlags>(FEATURE_FLAGS_CACHE_KEY);
  if (cached) return cached;

  if (!inFlightFeatureFlags) {
    inFlightFeatureFlags = request<FeatureFlags>("/features")
      .then((flags) => {
        ttlCache.set(FEATURE_FLAGS_CACHE_KEY, flags, FEATURE_FLAGS_TTL_MS);
        return flags;
      })
      .finally(() => {
        inFlightFeatureFlags = null;
      });
  }
  return inFlightFeatureFlags;
}
