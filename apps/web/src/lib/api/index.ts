/**
 * Barrel re-export for the modular API layer.
 *
 * Every public type and function that was previously exported from
 * the monolithic api.ts is re-exported here so that all existing
 * `import { ... } from "@/lib/api"` statements continue to work.
 */

export { ApiError } from "./client";
export type { JsonObject, NullableDateTime } from "./client";

export {
  getCurrentUser,
  changePassword,
  guestLogin,
  getGuestSettings,
  updateGuestSettings,
} from "./auth";

export type {
  UserRole,
  RegistrationMode,
  AuthStatus,
  CurrentUserInfo,
  GuestSettings,
} from "./auth";

export {
  getRegistrationSettings,
  updateRegistrationSettings,
  listInviteCodes,
  createInviteCode,
  revokeInviteCode,
  listAdminUsers,
  updateAdminUser,
  resetAdminUserPassword,
  getAdminUsageByUsers,
} from "./admin";

export type {
  RegistrationSettings,
  InviteCodeItem,
  CreateInviteCodePayload,
  AdminUserItem,
  UpdateAdminUserPayload,
  AdminUsageCredentialFilter,
  AdminUsageSummary,
  AdminUsageUserItem,
  AdminUsageUsersResponse,
} from "./admin";

export {
  listPersonalNotes,
  getPersonalNote,
  savePersonalNote,
  deletePersonalNote,
} from "./notes";

export type {
  PersonalNoteSummary,
  PersonalNoteListResponse,
  PersonalChapterNote,
  DeletePersonalNoteResponse,
} from "./notes";

export {
  listCourseOverview,
  getCourse,
  getHealthStatus,
  createCourse,
  updateCourse,
  postExamReset,
  deleteCourse,
  getContentTree,
  restructureNotes,
  saveGeneratedNotes,
  listGeneratedNoteBatches,
  getAiNoteForNode,
  uploadFile,
  scrapeUrl,
  listAuthSessions,
  canvasBrowserLogin,
  fetchCanvasCourseInfo,
  updateCourseLayout,
  listCourseProblemSets,
  mountProblemSetToCourse,
  unmountProblemSetFromCourse,
  reorderCourseProblemSets,
  forkCourseProblemSet,
  initCourseChaptersFromProblemSet,
  mapProblemSetSectionsToCourseChapters,
} from "./courses";

export type {
  CourseWorkspaceFeatures,
  CourseAutoScrapeSettings,
  CourseMetadata,
  CourseVisibility,
  Course,
  CourseOverviewCard,
  HealthStatus,
  PostExamResetResponse,
  ContentNode,
  RestructuredNotes,
  AuthSessionSummary,
  AiNoteForNode,
  MountedProblemSetSectionSummary,
  MountedProblemSetItem,
  ForkProblemSetResult,
  InitChaptersFromSetResult,
  MapSectionsToChaptersResult,
} from "./courses";

export {
  streamChat,
  listChatSessions,
  getChatSessionMessages,
  getChatGreeting,
} from "./chat";

export type {
  ChatAction,
  ChatHistoryMessage,
  ChatSessionSummary,
  ChatProvenance,
  ChatMessageMetadata,
  ClarifyOption,
  PlanProgressEvent,
  ImageAttachment,
  BlockUpdateOp,
  CognitiveState,
} from "./chat";

export {
  listWrongAnswers,
  retryWrongAnswer,
  deriveQuestion,
  diagnoseWrongAnswer,
  getWrongAnswerStats,
  extractQuiz,
  listProblems,
  importQuizProblems,
  importQuizFile,
  startQuizImportJob,
  startQuizFileImportJob,
  startQuizSourceImportJob,
  getQuizImportJob,
  cancelQuizImportJob,
  generateProblemExplanation,
  updateProblemCoverage,
  applyProblemSrsAction,
  checkCourseNoteCoverage,
  reconcileCourseChapters,
  batchCompleteCourseSolutions,
  getProblemDetail,
  getProblemCode,
  updateProblem,
  archiveProblem,
  batchArchiveProblems,
  listGeneratedQuizBatches,
  saveGeneratedQuiz,
  submitAnswer,
  startQuizRound,
  getActiveQuizRound,
  listPastQuizRounds,
  abandonQuizRound,
  generateFlashcards,
  saveGeneratedFlashcards,
  listGeneratedFlashcardBatches,
  reviewFlashcard,
  updateFlashcard,
  archiveFlashcard,
  batchArchiveFlashcards,
  getConceptFlashcardCoverage,
  syncFlashcardsByConcepts,
  getDueFlashcards,
  importApkgFlashcards,
  getLectorOrderedFlashcards,
  getWrongAnswerReview,
  getConfusionPairs,
} from "./practice";

export type {
  DerivedQuestionResult,
  WrongAnswerStats,
  WrongAnswer,
  QuizProblem,
  QuizProblemDetail,
  NoteCoverage,
  ProblemSourceCategory,
  CoverageFilterStatus,
  UserDecidableCoverageStatus,
  ImportProblemItemPayload,
  ImportProblemsPayload,
  ImportProblemsResult,
  ImportJobStatus,
  ImportJobStatusResponse,
  ImportSourceJobPayload,
  GenerateExplanationResult,
  UpdateCoverageResult,
  CheckCoverageResult,
  ChapterAssignmentMode,
  ReconcileChaptersResult,
  BatchCompleteSolutionsResult,
  ProblemSrsAction,
  ProblemSrsActionResult,
  UpdateProblemPayload,
  GeneratedQuizBatchSummary,
  SavedGeneratedQuizBatch,
  ExtractQuizResult,
  QuizNodeFailure,
  GeneratedAssetBatchSummary,
  JudgePoint,
  AnswerResult,
  ExecutionEvidencePayload,
  ProblemCodeResult,
  QuizRoundKind,
  QuizRoundStatus,
  QuizRoundItem,
  QuizRoundProgress,
  QuizRoundDetail,
  QuizRoundSummary,
  QuizRoundAbandonResult,
  PrerequisiteGap,
  DueFlashcardsResult,
  ImportApkgFlashcardsResult,
  Flashcard,
  UpdateFlashcardPayload,
  FlashcardRef,
  LectorFlashcard,
  LectorOrderResult,
  ConceptFlashcardCoverageItem,
  ConceptFlashcardCoverageResponse,
  SyncFlashcardsByConceptsPayload,
  SyncFlashcardsByConceptsResponse,
  ConfusionPair,
  ConfusionPairsResult,
} from "./practice";

export {
  getCourseProgress,
  getLearningOverview,
  getGlobalTrends,
  getMemoryTimeline,
  getMemoryStats,
  triggerConsolidation,
  getKnowledgeGraph,
  getExamPrepPlan,
  saveStudyPlan,
  listStudyPlanBatches,
  getStudyPlans,
  listAgentTasks,
  submitAgentTask,
  approveAgentTask,
  rejectAgentTask,
  cancelAgentTask,
  listStudyGoals,
  createStudyGoal,
  updateStudyGoal,
  getNextAction,
  listTemplates,
  applyTemplate,
  getForgettingForecast,
  getMisconceptionDashboard,
  getReviewSession,
  submitReviewRating,
  listAgendaRuns,
  logAgentDecision,
  getVelocity,
  getCompletionForecast,
  getTransferOpportunities,
  getWeeklyReport,
} from "./progress";

export type {
  CourseProgress,
  WeeklyReport,
  MisconceptionItem,
  MisconceptionDashboard,
  LearningOverview,
  LearningTrends,
  MemoryTimelineConceptItem,
  MemoryTimelineDay,
  MemoryTimelineResponse,
  MemoryStats,
  ForgettingPrediction,
  ForgettingForecast,
  KnowledgeGraphNode,
  KnowledgeGraphEdge,
  ReviewItem,
  ReviewSession,
  AgentTask,
  AgentTaskStepResult,
  AgentTaskReview,
  AgentTaskVerifierDiagnostics,
  LearningTemplate,
  NextActionResponse,
  StudyGoal,
  CreateGoalRequest,
  UpdateGoalRequest,
  AgendaRun,
  AgendaDecisionLogRequest,
  StudyPlanResponse,
  VelocityResult,
  CompletionForecast,
  TransferOpportunity,
} from "./progress";

export {
  getLearningProfile,
  setPreference,
  getLlmRuntimeConfig,
  updateLlmRuntimeConfig,
  testLlmRuntimeConnection,
  getPersonalAiConfig,
  updatePersonalAiConfig,
  testPersonalAiConnection,
  getOllamaModels,
  listPreferenceSignals,
  dismissPreference,
  restorePreference,
  dismissSignal,
  restoreSignal,
  dismissMemory,
  restoreMemory,
  getSchedulingPreferences,
  updateSchedulingPreferences,
} from "./preferences";

export type {
  Preference,
  MemoryProfileItem,
  LearningProfile,
  LlmRuntimeConfig,
  LlmConnectionTestResult,
  PersonalLlmProviderStatus,
  PersonalAiConfig,
  PersonalAiConfigUpdate,
  PersonalAiTestRequest,
  OllamaModel,
  PreferenceSignal,
  SchedulingPreferences,
} from "./preferences";

export {
  listCourseConcepts,
  extractCourseConcepts,
  renameCourseConcept,
  mergeCourseConcepts,
  deleteCourseConcept,
  applyConceptSrsAction,
} from "./concepts";

export type {
  ConceptAnchorItem,
  ConceptMasterySummary,
  CourseConceptItem,
  CourseConceptMetrics,
  CourseConceptsResponse,
  ConceptExtractResult,
  ConceptSrsAction,
  ConceptSrsActionResponse,
} from "./concepts";

export {
  getUsageSummary,
  downloadExportSession,
  getAnkiExportUrl,
  getCalendarExportUrl,
} from "./usage";

export type {
  UsageSummary,
} from "./usage";

export {
  listIngestionJobs,
  syncCourse,
  createScrapeSource,
  listScrapeSources,
  updateScrapeSource,
  deleteScrapeSource,
  scrapeNow,
  listPendingSyncRuns,
  getPendingSyncRunDetail,
  applyPendingSyncRun,
  dismissPendingSyncRun,
} from "./ingestion";

export type {
  IngestionJobSummary,
  SyncResult,
  ScrapeSource,
  SyncReviewSectionItem,
  SyncReviewProblemItem,
  SyncReviewConceptItem,
  PendingSyncRunSummary,
  PendingSyncRunDetail,
  PendingSyncRunListResponse,
  ApplySyncRunResponse,
  DismissSyncRunResponse,
} from "./ingestion";

export {
  listNotifications,
  markNotificationRead,
  markAllNotificationsRead,
  markTaskNotificationsRead,
} from "./notifications";

export type {
  AppNotification,
  NotificationsResponse,
} from "./notifications";

export { getFeatureFlags } from "./features";
export type { FeatureFlags } from "./features";

export { interviewTurn, getDemoCourse } from "./onboarding";
export type {
  OnboardingRequest,
  OnboardingResponse,
  OnboardingAction,
  SpaceLayoutResponse,
  DemoCourseResponse,
} from "./onboarding";

export { getTodayQueue } from "./today";
export type {
  TodayQueue,
  TodayQueueBudget,
  TodayQueueItem,
  TodayQueueProblem,
  TodayQueueCardItem,
  TodayQueueKind,
  TodayQueueCounts,
  TodayCourseBreakdown,
  TodayQueueParams,
  SprintState,
  SprintCourse,
} from "./today";

export {
  createDevicePairingCode,
  listDeviceTokens,
  revokeDeviceToken,
} from "./device-tokens";
export type {
  DevicePairingCodeResponse,
  DeviceTokenItem,
} from "./device-tokens";

export {
  listSourceLabels,
  createSourceLabel,
  getQuestionBankSummary,
  listQuestionBank,
  batchUpdateQuestionBankProblems,
  setCourseProblemsVisibility,
  updateCourseProblemBinding,
  alignQuestionBankConcepts,
  pullProblemsForConcept,
  buildQuestionBankPracticeSet,
} from "./question-bank";

export type {
  SourcePriority,
  BankStatus,
  PaperKind,
  ShieldOverride,
  PaperShieldState,
  ShieldedPaperSummary,
  SourceLabelItem,
  QuestionBankItem,
  QuestionBankListResponse,
  QuestionBankSummary,
  BatchUpdateBankProblemsPayload,
  BatchUpdateBankProblemsResponse,
  AlignConceptsResult,
  PullForConceptResponse,
  BankAttemptStatus,
  BankPracticeOrder,
  BankPracticeSetRequest,
  BankPracticeSetResponse,
} from "./question-bank";

export {
  previewExam,
  startExam,
  getActiveExam,
  submitExam,
  listExamHistory,
  getExamReport,
  abandonExam,
  overrideExamScores,
  gradeGuestExamPaper,
} from "./exams";

export type {
  ExamFilterPayload,
  ExamPreviewResponse,
  ExamStartPayload,
  ExamQuestionItem,
  ExamActiveSection,
  ExamRoundActive,
  ExamAnswerInput,
  ExamReportBreakdownItem,
  ExamSectionScoreBreakdown,
  ExamReportItem,
  ExamReport,
  ExamHistoryItem,
  GuestExamGradePayload,
} from "./exams";

export {
  listExamTemplates,
  createExamTemplate,
  updateExamTemplate,
  deleteExamTemplate,
  listExamPapers,
  getExamPaper,
  createManualExamPaper,
  updateExamPaper,
  deleteExamPaper,
  generatePapersFromTemplate,
  fillExamPaperGaps,
  importExamPaperText,
  importExamPaperFile,
  startExamFromPaper,
  exportExamPaperMarkdown,
  autofillExamPaperWorkbench,
  publishSavedExamPaperToSet,
  publishDraftExamPaperToSet,
  setCoursePaperShieldPreference,
  startCourseMountedPaperExam,
} from "./exam-papers";

export {
  listUploadedSources,
  deleteUploadSession,
  uploadFileChunked,
} from "./uploads";

export type {
  UploadedSourcePdfInfo,
  UploadedSourceInfo,
  UploadSessionInfo,
  ChunkedUploadProgress,
} from "./uploads";

export {
  getImportCenterConfig,
  startUnifiedImportJob,
  getUnifiedImportJob,
  applyUnifiedImportJob,
  resumeUnifiedImportJob,
  cancelUnifiedImportJob,
  isSuspiciousChapterExplosion,
} from "./import-center";

export type {
  ImportCenterConfig,
  UnifiedImportTargetMode,
  UnifiedImportSourceRole,
  UnifiedImportSourceSpec,
  UnifiedImportCreatePayload,
  UnifiedImportApplyPayload,
  ChapterAlignmentItem,
  ChapterAlignmentPlan,
  QAMatchReport,
  QAVerificationFlaggedSample,
  QAVerificationReport,
  UnifiedImportSourceSummary,
  UnifiedImportProblemPreview,
  UnifiedImportApplyResult,
  UnifiedImportPauseInfo,
  UnifiedImportDiagnosticSummaryItem,
  UnifiedImportDiagnosticItem,
  UnifiedImportDiagnosticLog,
  UnifiedImportJobResponse,
} from "./import-center";

export type {
  ConceptMode,
  ShortageStrategy,
  PaperOrigin,
  ConceptQuotaSpec,
  ExamTemplateSectionSpec,
  ExamTemplate,
  ExamPaperSectionInput,
  ExamPaperProblemPreview,
  ExamPaperSectionView,
  ExamPaperSummary,
  ExamPaperDetail,
  ExamPaperGenerateResponse,
  ExamPaperExportResponse,
  WorkbenchAutofillSectionInput,
  WorkbenchAutofillRequest,
  WorkbenchAutofillSectionResult,
  WorkbenchAutofillResponse,
  PublishPaperToSetPayload,
  PublishDraftPaperToSetPayload,
  PublishPaperToSetResponse,
} from "./exam-papers";

export {
  listProblemSets,
  createProblemSet,
  getProblemSetDetail,
  updateProblemSet,
  deleteProblemSet,
  createProblemSetSection,
  updateProblemSetSection,
  getProblemSetSectionDeletePreview,
  deleteProblemSetSection,
  setProblemSetPaperShieldPreference,
  listProblemSetProblems,
  createProblemSetProblem,
  updateProblemSetProblem,
  deleteProblemSetProblem,
  batchUpdateProblemSetProblems,
  batchDeleteProblemSetProblems,
  batchCompleteProblemSetSolutions,
  transferProblems,
  buildProblemSetPracticeSet,
  updateProblemSetPreference,
  listProblemSetWrongAnswers,
  markWrongAnswerMastered,
  getActiveProblemSetExam,
  listProblemSetExamHistory,
  startProblemSetPaperExam,
  gradeGuestProblemSetPaperExam,
  submitProblemSetExam,
  getProblemSetExamReport,
  overrideProblemSetExamScores,
  abandonProblemSetExam,
  getProblemSetPaperDetail,
  exportProblemSetPaperMarkdown,
  importProblemSetPaperText,
  importProblemSetPaperFile,
  forkProblemSet,
} from "./problem-sets";

export type {
  ProblemSetOrganizationMode,
  ProblemSetSectionType,
  ProblemSetVisibility,
  ProblemSetPaperSectionConfig,
  ProblemSetPaperConfig,
  ProblemSetSection,
  ProblemSetSummary,
  ProblemSetListResponse,
  ProblemSetDetail,
  ProblemSetCreatePayload,
  ProblemSetUpdatePayload,
  ProblemSetSectionCreatePayload,
  ProblemSetSectionUpdatePayload,
  ProblemSetProblemCreatePayload,
  ProblemSetProblemUpdatePayload,
  ProblemSetProblemsResponse,
  ProblemSetPracticePayload,
  ProblemSetWrongAnswerItem,
  ProblemSetPaperProblemPreview,
  ProblemSetPaperSectionPreview,
  ProblemSetPaperDetail,
  ProblemSetPaperImportResponse,
  ProblemSetPaperExportResponse,
  SectionDeletePreview,
  SetProblemBatchResult,
  ProblemTransferPayload,
  ProblemTransferResponse,
} from "./problem-sets";
