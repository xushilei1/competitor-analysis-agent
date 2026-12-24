/** 与后端 API（设计文档 §9）对应的类型定义。 */

export type ProductCandidate = {
  name: string;
  website_url: string;
  category: string;
  one_liner: string;
  confidence: number;
};

export type ResolveResponse = {
  candidates: ProductCandidate[];
  needs_disambiguation: boolean;
  translated_query?: string | null;
};

export type ProductInput = {
  name: string;
  website_url?: string | null;
  category?: string | null;
  one_liner?: string | null;
};

export type CompetitorCandidate = {
  name: string;
  website_url: string;
  reason: string;
};

export type DiscoverResponse = {
  candidates: CompetitorCandidate[];
};

export type CompetitorInput = {
  name: string;
  website_url: string;
};

export type DisableableDimension =
  | "positioning"
  | "features"
  | "reviews"
  | "social"
  | "swot"
  | "opportunities";

export type CustomDimensionInput = {
  name: string;
  description: string;
  fields: string[];
};

export type ExtraUrlInput = {
  scope_key: string;
  url: string;
};

export type JobOptionsPayload = {
  language?: "zh" | "en";
  force_refresh?: boolean;
  disabled_dimensions?: DisableableDimension[];
  custom_dimensions?: CustomDimensionInput[];
  extra_urls?: ExtraUrlInput[];
};

export type JobCreatePayload = {
  product: ProductInput;
  competitors: CompetitorInput[];
  options: JobOptionsPayload;
};

export type JobCreateResponse = {
  job_token: string | null;
  status: string;
  report_access_token: string | null;
  duplicate: boolean;
};

export type ProgressUnit = {
  competitor_key: string;
  source_type: string;
  status: string;
};

export type JobProgress = {
  stage: string | null;
  completed_units: number;
  total_units: number;
  percent: number;
  units: ProgressUnit[];
};

export type JobError = {
  code: string;
  message: string;
  stage: string | null;
};

export type JobStatus = {
  status: string;
  stage: string | null;
  progress: JobProgress;
  error: JobError | null;
  report_access_token: string | null;
  manage_token: string | null;
  report_id: string | null;
  created_at: string | null;
  started_at: string | null;
  finished_at: string | null;
};

export type ClaimType = "fact" | "inference";
export type Confidence = "high" | "medium" | "low";
export type FeatureStatus = "supported" | "partial" | "unsupported" | "unknown";

export type Claim = {
  statement: string;
  claim_type: ClaimType;
  confidence: Confidence;
  citations: string[];
  basis?: string | null;
};

export type Opportunity = Claim & { title: string };

export type FeatureMatrixRow = {
  feature: string;
  category: string;
  values: Record<string, FeatureStatus>;
  evidence: Record<string, string[]>;
};

export type ReviewTheme = {
  theme: string;
  excerpt: string;
  citations: string[];
};

export type ReviewItem = {
  scope_key: string;
  platform: string;
  rating: number | null;
  review_count: number | null;
  source_ids: string[];
  pros: ReviewTheme[];
  cons: ReviewTheme[];
};

export type SocialItem = {
  scope_key: string;
  platform: string;
  mention_level: "high" | "medium" | "low" | "unknown";
  sentiment: "positive" | "mixed" | "negative" | "unknown";
  source_ids: string[];
  topics: { topic: string; summary: string; citations: string[] }[];
};

export type SwotItem = {
  scope_key: string;
  strengths: Claim[];
  weaknesses: Claim[];
  note: string | null;
};

export type PricingPlan = {
  scope_key: string;
  plan_name: string;
  price: number | null;
  currency: string | null;
  billing_period: string | null;
  unit: string | null;
  normalized_monthly_per_seat: number | null;
  limits: string | null;
  trial: boolean | null;
  source_ids: string[];
};

export type CoverageItem = {
  scope_key: string;
  source_type: string;
  platform: string;
  status: string;
  url: string | null;
  fetched_at: string | null;
};

export type SourceItem = {
  id: string;
  source_type: string;
  platform: string;
  url: string;
  title: string | null;
  fetched_at: string | null;
  snippet: string | null;
};

export type ReportContent = {
  schema_version: string;
  report_id: string;
  generated_at: string;
  language: string;
  subject: {
    key: string;
    name: string;
    website_url: string | null;
    category: string | null;
    one_liner: string | null;
  };
  competitors: { key: string; name: string; website_url: string | null }[];
  sections: {
    pricing: { plans: PricingPlan[]; notes: Claim[] };
    coverage: CoverageItem[];
    sources: SourceItem[];
    overview?: { summary: Claim } | null;
    positioning?: {
      items: {
        scope_key: string;
        target_users: string[];
        statement: string;
        claim_type: ClaimType;
        confidence: Confidence;
        citations: string[];
      }[];
    } | null;
    features?: {
      categories: string[];
      matrix: FeatureMatrixRow[];
    } | null;
    reviews?: { items: ReviewItem[] } | null;
    social?: { items: SocialItem[] } | null;
    swot?: { items: SwotItem[] } | null;
    opportunities?: Opportunity[] | null;
    custom_dimensions?: {
      name: string;
      description: string | null;
      data_sufficient: boolean;
      findings: Claim[];
      note: string | null;
    }[] | null;
  };
};

export type LinkUpdateResponse = {
  report_id: string;
  access_token: string | null;
  expires_at: string | null;
  revoked: boolean;
};

export type ReportResponse = {
  report_id: string;
  schema_version: string;
  generated_at: string | null;
  content: ReportContent;
};

export type HistoryReportItem = {
  report_id: string;
  title: string;
  product_name: string;
  competitor_names: string[];
  created_at: string | null;
  expires_at: string | null;
  access_token: string;
  link_active: boolean;
  schema_version: string;
};

export type HistoryResponse = {
  reports: HistoryReportItem[];
};
