import { invoke } from "./invoke";
import { publication, type Submission } from "./communityPublication";

export type Paged<T> = { items: T[]; page: number; totalPages: number };
type Method = "GET" | "POST" | "PUT" | "DELETE";

/** A reviewer request under /admin. The service checks the reviewer role on every call. */
export function admin<T>(method: Method, path: string[], options: { query?: Record<string, string | number | undefined>; body?: unknown } = {}) {
  const query = Object.entries(options.query ?? {})
    .filter((entry): entry is [string, string | number] => entry[1] !== undefined && entry[1] !== "")
    .map(([key, value]): [string, string] => [key, String(value)]);
  return publication<T>({ action: "admin", method, path, query, body: options.body });
}

export type HashEvidence = { kind: "provider_metadata" | "publisher_claim" | "reviewer_computed" | "service_computed" };
export type ReviewSource = { canonicalUrl: string; downloadUrl: string; revision: string; upstreamPath: string; state: string };
export type ReviewFile = {
  id: string;
  path: string;
  role: string;
  sha256: string;
  sizeBytes?: number;
  uploadId?: string;
  hashEvidence: HashEvidence[];
  sources: ReviewSource[];
};
export type ReviewSubmission = Omit<Submission, "version"> & {
  createdAt?: string;
  version: Omit<Submission["version"], "files"> & { files: ReviewFile[]; workflowFileId?: string };
};
export type ReviewResult = { id: string; submission?: Submission; error?: { code: string } };

/** Roles the service publishes only after a hash that is not the publisher's own claim. */
const independentRoles = ["package", "rvc_weight", "rvc_index", "gpt_weight", "sovits_weight", "weight", "workflow"];
export function needsHash(file: ReviewFile) {
  return independentRoles.includes(file.role) && !file.hashEvidence.some((evidence) => evidence.kind !== "publisher_claim");
}

/** Downloads a file natively and returns its SHA-256. */
export function hashDownload(url: string) {
  return invoke<{ sha256: string; sizeBytes: number }>("community_review_hash", { url });
}

export type Report = {
  id: string;
  assetId: string;
  assetTitle?: string;
  versionId?: string;
  reason: string;
  details?: string;
  state: "open" | "resolved" | "dismissed";
  resolution?: string;
  createdAt: string;
};
export type Claim = {
  id: string;
  assetId: string;
  claimantId: string;
  upstreamUrl: string;
  evidence: string;
  state: "pending" | "approved" | "rejected";
  reason?: string;
  createdAt: string;
};
export type SourceCheck = { sourceId: string; assetId: string; title: string; state: string; checkedAt: string; error?: string | null };
export type Badge = { userId: string; kind: "affiliate" | "verified"; organization: string; organizationEn?: string; grantedAt?: string };
