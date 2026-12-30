import AppKit
import SwiftUI
import UniformTypeIdentifiers
import Darwin

enum OutputMode: String, Codable, CaseIterable, Identifiable {
    case mono, dual, both
    var id: Self { self }
    var label: String {
        switch self {
        case .mono: return "Chỉ tiếng Việt"
        case .dual: return "Chỉ song ngữ"
        case .both: return "Cả hai"
        }
    }
    var epubLabel: String {
        switch self {
        case .dual: return "Song ngữ (-dual.epub)"
        case .mono: return "Đơn ngữ (-vi.epub)"
        case .both: return "Cả hai"
        }
    }
    var printOptionLabel: String {
        switch self {
        case .mono: return "Chỉ ngôn ngữ đích (Đơn ngữ)"
        case .dual: return "Song ngữ"
        case .both: return "Cả hai"
        }
    }
}

enum PDFEngine: String, Codable, CaseIterable, Identifiable {
    case fast, deep
    var id: Self { self }
    var label: String {
        switch self {
        case .fast: return "Nhanh · Giữ bố cục"
        case .deep: return "Dịch kỹ · Dựng PDF sạch"
        }
    }
    var shortLabel: String {
        switch self {
        case .fast: return "Nhanh"
        case .deep: return "Dịch kỹ"
        }
    }
}

enum SourceLanguage: String, Codable, CaseIterable, Identifiable {
    case en, auto, ja, zh, vi, fr, de
    var id: Self { self }
    var label: String {
        switch self {
        case .en: return "Tiếng Anh (en)"
        case .auto: return "Tự động (auto)"
        case .ja: return "Tiếng Nhật (ja)"
        case .zh: return "Tiếng Trung (zh)"
        case .vi: return "Tiếng Việt (vi)"
        case .fr: return "Tiếng Pháp (fr)"
        case .de: return "Tiếng Đức (de)"
        }
    }
}

enum TargetLanguage: String, Codable, CaseIterable, Identifiable {
    case vi, en, ja, zh
    var id: Self { self }
    var label: String {
        switch self {
        case .vi: return "Tiếng Việt (vi)"
        case .en: return "Tiếng Anh (en)"
        case .ja: return "Tiếng Nhật (ja)"
        case .zh: return "Tiếng Trung (zh)"
        }
    }
}

enum EpubMode: String, Codable, CaseIterable, Identifiable {
    case dual, mono
    var id: Self { self }
    var label: String {
        switch self {
        case .dual: return "Song ngữ"
        case .mono: return "Đơn ngữ"
        }
    }
    var outputMode: OutputMode {
        self == .dual ? .dual : .mono
    }
}

enum Cost: String, Codable, CaseIterable, Identifiable {
    case unconfirmed, free, paid
    var id: Self { self }
    var label: String {
        switch self {
        case .unconfirmed: return "Chưa xác nhận"
        case .free: return "Tôi xác nhận đây là Free Tier"
        case .paid: return "Tôi cho phép API có thể tính phí"
        }
    }
}

enum WorkKind: String, Codable {
    case preview, full
}

enum Route: String, Codable, CaseIterable, Identifiable {
    case cloud, ollama
    var id: Self { self }
    var label: String {
        switch self {
        case .cloud: return "SiliconFlow Free (Đám mây)"
        case .ollama: return "Dịch trên Mac (Ollama)"
        }
    }
}

enum SettingsTab: Hashable {
    case api, local
}

enum LocalModel: String, Codable, CaseIterable, Identifiable {
    case medium = "translategemma:12b"
    case small = "translategemma:4b"
    case large = "translategemma:27b"
    var id: Self { self }
    var size: String {
        switch self {
        case .small: return "3,3 GB"
        case .medium: return "8,1 GB"
        case .large: return "17 GB"
        }
    }
    var label: String { "\(rawValue) · \(size)" }
    static var allowed: [LocalModel] {
        ProcessInfo.processInfo.physicalMemory >= 32 * 1_073_741_824 ? allCases : [.medium, .small]
    }
}

struct Provider: Codable, Identifiable, Equatable {
    var id: String
    var name: String
    var url: String
    var model: String
    var qps = 4
    var enabled = false
    var cost = Cost.unconfirmed

    init(id: String, name: String, url: String, model: String, qps: Int = 4, enabled: Bool = false, cost: Cost = .unconfirmed) {
        self.id = id
        self.name = name
        self.url = url
        self.model = model
        self.qps = qps
        self.enabled = enabled
        self.cost = cost
    }

    enum CodingKeys: String, CodingKey {
        case id, name, url, model, qps, enabled, cost
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = try c.decode(String.self, forKey: .id)
        name = (try? c.decodeIfPresent(String.self, forKey: .name)) ?? id
        url = (try? c.decodeIfPresent(String.self, forKey: .url)) ?? ""
        model = (try? c.decodeIfPresent(String.self, forKey: .model)) ?? ""
        qps = max(1, (try? c.decodeIfPresent(Int.self, forKey: .qps)) ?? 4)
        enabled = (try? c.decodeIfPresent(Bool.self, forKey: .enabled)) ?? false
        if let rawCost = try? c.decodeIfPresent(String.self, forKey: .cost),
           let parsedCost = Cost(rawValue: rawCost) {
            cost = parsedCost
        } else {
            cost = .unconfirmed
        }
    }

    var isFreePreset: Bool { id == "siliconflow-free" }

    static let freePresets = [
        Provider(id: "siliconflow-free", name: "SiliconFlow Free", url: "",
                 model: "server-default", qps: 4, enabled: true, cost: .free),
    ]

    static let custom = Provider(id: "custom", name: "OpenAI-compatible tùy chỉnh", url: "", model: "", qps: 2)

    static let templates = freePresets + [
        Provider(id: "deepinfra", name: "DeepInfra (DeepSeek-V3.2)",
                 url: "https://api.deepinfra.com/v1/openai", model: "deepseek-ai/DeepSeek-V3.2", qps: 4),
        Provider(id: "deepseek", name: "DeepSeek API",
                 url: "https://api.deepseek.com/v1", model: "deepseek-chat", qps: 4),
        Provider(id: "gemini", name: "Gemini Free Tier",
                 url: "https://generativelanguage.googleapis.com/v1beta/openai/", model: "gemini-2.5-flash", qps: 2),
        Provider(id: "openai", name: "OpenAI GPT",
                 url: "https://api.openai.com/v1", model: "gpt-4.1-mini", qps: 2),
        Provider(id: "gemini-pro", name: "Gemini · tín dụng Google AI Pro",
                 url: "https://generativelanguage.googleapis.com/v1beta/openai/", model: "gemini-2.5-pro", qps: 2),
        custom,
    ]
}

struct Settings: Codable {
    var freeOnly = true
    var mode = OutputMode.mono
    var pdfEngine: PDFEngine? = .fast
    var epubMode: EpubMode? = .dual
    var providers = Provider.templates
    var workers = 4
    var batchPages = 50
    var maxSwitches = 2
    var allowPaidFallback: Bool? = false
    var unattendedMode: Bool? = false
    var route: Route? = .cloud
    var ollamaModel: LocalModel? = .medium
    var ollamaWorkers: Int? = 1
    var autoUnloadOllama: Bool? = true

    init() {}

    enum CodingKeys: String, CodingKey {
        case freeOnly, mode, pdfEngine, epubMode, providers, workers, batchPages, maxSwitches, allowPaidFallback, unattendedMode
        case route, ollamaModel, ollamaWorkers, autoUnloadOllama
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        freeOnly = (try? c.decodeIfPresent(Bool.self, forKey: .freeOnly)) ?? true
        if let rawMode = try? c.decodeIfPresent(String.self, forKey: .mode),
           let parsedMode = OutputMode(rawValue: rawMode) {
            mode = parsedMode
        } else {
            mode = .mono
        }
        if let rawEngine = try? c.decodeIfPresent(String.self, forKey: .pdfEngine),
           let parsedEngine = PDFEngine(rawValue: rawEngine) {
            pdfEngine = parsedEngine
        } else {
            pdfEngine = .fast
        }
        if let rawEpub = try? c.decodeIfPresent(String.self, forKey: .epubMode) {
            epubMode = EpubMode(rawValue: rawEpub)
        } else {
            epubMode = nil
        }
        providers = (try? c.decodeIfPresent([Provider].self, forKey: .providers)) ?? Provider.templates
        workers = max(1, min(4, (try? c.decodeIfPresent(Int.self, forKey: .workers)) ?? 4))
        batchPages = max(1, min(50, (try? c.decodeIfPresent(Int.self, forKey: .batchPages)) ?? 50))
        maxSwitches = max(0, min(10, (try? c.decodeIfPresent(Int.self, forKey: .maxSwitches)) ?? 2))
        allowPaidFallback = (try? c.decodeIfPresent(Bool.self, forKey: .allowPaidFallback)) ?? false
        unattendedMode = (try? c.decodeIfPresent(Bool.self, forKey: .unattendedMode)) ?? false
        if let rawRoute = try? c.decodeIfPresent(String.self, forKey: .route),
           let parsedRoute = Route(rawValue: rawRoute) {
            route = parsedRoute
        } else {
            route = .cloud
        }
        if let rawOllama = try? c.decodeIfPresent(String.self, forKey: .ollamaModel),
           let parsedOllama = LocalModel(rawValue: rawOllama) {
            ollamaModel = parsedOllama
        } else {
            ollamaModel = .medium
        }
        ollamaWorkers = (try? c.decodeIfPresent(Int.self, forKey: .ollamaWorkers)) ?? 1
        autoUnloadOllama = (try? c.decodeIfPresent(Bool.self, forKey: .autoUnloadOllama)) ?? true
    }
}

struct ChapterProgress: Codable, Identifiable, Equatable {
    var index: Int
    var id: String
    var title: String
    var startPage: Int
    var endPage: Int
    var pages: Int
    var status: String
    var durationSeconds: Double?
    var provider: String
    var file: String?
    var error: String?

    enum CodingKeys: String, CodingKey {
        case index, id, title, startPage, endPage, pages, status, durationSeconds, provider, file, error
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        let idx = (try? c.decodeIfPresent(Int.self, forKey: .index)) ?? 1
        index = idx
        id = (try? c.decodeIfPresent(String.self, forKey: .id)) ?? "ch-\(idx)"
        title = (try? c.decodeIfPresent(String.self, forKey: .title)) ?? "Chương \(idx)"
        startPage = (try? c.decodeIfPresent(Int.self, forKey: .startPage)) ?? idx
        endPage = (try? c.decodeIfPresent(Int.self, forKey: .endPage)) ?? startPage
        pages = (try? c.decodeIfPresent(Int.self, forKey: .pages)) ?? max(1, endPage - startPage + 1)
        status = (try? c.decodeIfPresent(String.self, forKey: .status)) ?? "pending"
        durationSeconds = try? c.decodeIfPresent(Double.self, forKey: .durationSeconds)
        provider = (try? c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        file = try? c.decodeIfPresent(String.self, forKey: .file)
        error = try? c.decodeIfPresent(String.self, forKey: .error)
    }

    var statusLabel: String {
        switch status {
        case "done":
            if let dur = durationSeconds, dur > 0 {
                return String(format: "Đã xong · %.1fs", dur)
            }
            return "Đã xong"
        case "running":
            return "Đang dịch…"
        case "skipped":
            return "Đã bỏ qua"
        case "failed":
            return "Lỗi"
        default:
            return "Chờ dịch"
        }
    }
}

enum JobPhase: String, Codable, CaseIterable {
    case queued, preparing, analyzingLayout = "analyzing_layout", extractingGlossary = "extracting_glossary"
    case translating, pausing, paused, resuming, retrying, rendering, completed, failed, cancelling, cancelled

    var isWorking: Bool {
        [.preparing, .analyzingLayout, .extractingGlossary, .translating, .resuming, .retrying, .rendering].contains(self)
    }

    var label: String {
        switch self {
        case .queued: return "Đang chờ"
        case .preparing: return "Chuẩn bị"
        case .analyzingLayout: return "Phân tích bố cục"
        case .extractingGlossary: return "Trích xuất thuật ngữ"
        case .translating: return "Dịch văn bản"
        case .pausing: return "Đang tạm dừng an toàn"
        case .paused: return "Đã tạm dừng"
        case .resuming: return "Khôi phục checkpoint"
        case .retrying: return "Đang thử lại API"
        case .rendering: return "Dàn trang và xuất tệp"
        case .completed: return "Hoàn tất"
        case .failed: return "Cần xử lý lỗi"
        case .cancelling: return "Đang hủy"
        case .cancelled: return "Đã hủy"
        }
    }

    func allows(_ next: Self) -> Bool {
        if self == next { return true }
        if isWorking { return next.isWorking || [.completed, .failed, .pausing, .cancelling].contains(next) }
        switch self {
        case .queued: return next == .preparing
        case .paused, .failed, .cancelled: return next == .resuming
        case .pausing: return [.paused, .failed, .completed, .cancelling].contains(next)
        case .cancelling: return [.cancelled, .completed, .failed].contains(next)
        default: return false
        }
    }
}

struct PDFJob: Codable, Identifiable {
    var id = UUID()
    var path: String
    var mode: OutputMode?
    var pdfEngine: PDFEngine = .fast
    var kind: WorkKind?
    var startedKind: WorkKind? { kind }
    var done = 0
    var total = 0
    var chaptersDone = 0
    var chaptersTotal = 0
    var progressFraction: Double?
    var segmentDone: Int?
    var segmentTotal: Int?
    var chapters: [ChapterProgress] = []
    var bookDir: String?
    var primaryFile: String?
    var publishedFiles: [String]?
    var reviewPages: [Int]?
    var retainedPages: [Int]?
    var unresolvedSegments: Int?
    var provider = ""
    var result: String?
    var phase: JobPhase?
    var lastError: String?
    var langIn: String?
    var langOut: String?
    var pageRangeSpec: String?
    var selectedChapterIndices: [Int]?
    var skippedChapterIds: [String]?
    var totalSourcePages: Int?
    var name: String { URL(fileURLWithPath: path).lastPathComponent }
    var isEpub: Bool { URL(fileURLWithPath: path).pathExtension.lowercased() == "epub" }
    var formatLabel: String { isEpub ? "EPUB" : "PDF" }
    var reviewBadge: String? {
        guard result != nil, !isEpub else { return nil }
        if let pages = reviewPages, !pages.isEmpty { return "Kiểm tra \(pages.count) trang" }
        if let n = unresolvedSegments, n > 0 { return "Kiểm tra \(n) đoạn" }
        return nil
    }
    var qualityReport: URL? {
        guard !isEpub, let folder = result, let mode else { return nil }
        return URL(fileURLWithPath: folder, isDirectory: true)
            .appendingPathComponent(".work/quality-\(mode.rawValue).json")
    }
    var canChangePDFEngine: Bool {
        guard !isEpub else { return false }
        if result != nil { return true }
        return kind == nil && done == 0 && chaptersDone == 0 && (phase == nil || phase == .queued)
    }

    var languageBadge: String? {
        let src = (langIn ?? "en").uppercased()
        let dst = (langOut ?? "vi").uppercased()
        guard src != "EN" || dst != "VI" else { return nil }
        return "\(src) → \(dst)"
    }

    var scopeSummary: String? {
        if !isEpub {
            if let spec = pageRangeSpec, !spec.isEmpty { return "Trang \(spec)" }
        } else if let indices = selectedChapterIndices, !indices.isEmpty {
            return "\(indices.count) chương chọn"
        }
        return nil
    }

    private var cleanedParts: [String] {
        let stem = URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
        let rawParts = stem.components(separatedBy: " -- ")
            .map { $0.trimmingCharacters(in: .whitespacesAndNewlines) }
            .filter { part in
                guard !part.isEmpty else { return false }
                let lower = part.lowercased()
                if lower == "anna’s archive" || lower == "anna's archive" { return false }
                if part.count >= 16 && part.count <= 64 && part.allSatisfy({ $0.isHexDigit }) {
                    return false
                }
                return true
            }
        return rawParts
    }

    var displayTitle: String {
        let first = cleanedParts.first ?? URL(fileURLWithPath: path).deletingPathExtension().lastPathComponent
        return first.replacingOccurrences(of: "_ ", with: ": ")
    }

    var displayAuthorMeta: String? {
        let parts = cleanedParts
        guard parts.count > 1 else { return nil }
        return Array(parts.dropFirst().prefix(2)).joined(separator: " · ")
    }

    init(id: UUID = UUID(), path: String) {
        self.id = id
        self.path = path
    }

    enum CodingKeys: String, CodingKey {
        case id, path, mode, pdfEngine, kind, done, total, chaptersDone, chaptersTotal
        case progressFraction, segmentDone, segmentTotal, chapters
        case bookDir, primaryFile, publishedFiles, provider, result, phase, lastError, reviewPages, retainedPages
        case unresolvedSegments
        case langIn, langOut, pageRangeSpec, selectedChapterIndices, skippedChapterIds, totalSourcePages
    }

    init(from decoder: Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        id = (try? c.decodeIfPresent(UUID.self, forKey: .id)) ?? UUID()
        path = try c.decode(String.self, forKey: .path)
        if let rawMode = try? c.decodeIfPresent(String.self, forKey: .mode) {
            mode = OutputMode(rawValue: rawMode)
        } else {
            mode = nil
        }
        pdfEngine = (try? c.decode(PDFEngine.self, forKey: .pdfEngine)) ?? .fast
        if let rawKind = try? c.decodeIfPresent(String.self, forKey: .kind) {
            kind = WorkKind(rawValue: rawKind)
        } else {
            kind = nil
        }
        done = (try? c.decodeIfPresent(Int.self, forKey: .done)) ?? 0
        total = (try? c.decodeIfPresent(Int.self, forKey: .total)) ?? 0
        chaptersDone = (try? c.decodeIfPresent(Int.self, forKey: .chaptersDone)) ?? 0
        chaptersTotal = (try? c.decodeIfPresent(Int.self, forKey: .chaptersTotal)) ?? 0
        progressFraction = try? c.decodeIfPresent(Double.self, forKey: .progressFraction)
        segmentDone = try? c.decodeIfPresent(Int.self, forKey: .segmentDone)
        segmentTotal = try? c.decodeIfPresent(Int.self, forKey: .segmentTotal)
        chapters = (try? c.decodeIfPresent([ChapterProgress].self, forKey: .chapters)) ?? []
        bookDir = try? c.decodeIfPresent(String.self, forKey: .bookDir)
        primaryFile = try? c.decodeIfPresent(String.self, forKey: .primaryFile)
        publishedFiles = try? c.decodeIfPresent([String].self, forKey: .publishedFiles)
        reviewPages = try? c.decodeIfPresent([Int].self, forKey: .reviewPages)
        retainedPages = try? c.decodeIfPresent([Int].self, forKey: .retainedPages)
        unresolvedSegments = try? c.decodeIfPresent(Int.self, forKey: .unresolvedSegments)
        provider = (try? c.decodeIfPresent(String.self, forKey: .provider)) ?? ""
        result = try? c.decodeIfPresent(String.self, forKey: .result)
        let rawPhase = try? c.decodeIfPresent(String.self, forKey: .phase)
        if rawPhase == "needsReview" {
            phase = .completed
            progressFraction = 1
            lastError = nil
        } else {
            phase = rawPhase.flatMap(JobPhase.init(rawValue:))
            lastError = try? c.decodeIfPresent(String.self, forKey: .lastError)
        }
        langIn = try? c.decodeIfPresent(String.self, forKey: .langIn)
        langOut = try? c.decodeIfPresent(String.self, forKey: .langOut)
        pageRangeSpec = try? c.decodeIfPresent(String.self, forKey: .pageRangeSpec)
        selectedChapterIndices = try? c.decodeIfPresent([Int].self, forKey: .selectedChapterIndices)
        skippedChapterIds = try? c.decodeIfPresent([String].self, forKey: .skippedChapterIds)
        totalSourcePages = try? c.decodeIfPresent(Int.self, forKey: .totalSourcePages)
    }
}

struct InspectedDocInfo: Equatable {
    var path: String
    var format: String
    var pages: Int
    var chapters: [ChapterProgress]
}

struct WorkerEvent: Decodable {
    var event: String
    var message: String?
    var done: Int?
    var total: Int?
    var through: Int?
    var chapter_index: Int?
    var chapter_title: String?
    var chapters_done: Int?
    var chapters_total: Int?
    var segment_done: Int?
    var segment_total: Int?
    var book_dir: String?
    var primary_file: String?
    var merged_files: [String]?
    var pages_to_review: [Int]?
    var source_retained_pages: [Int]?
    var unresolved_segments: Int?
    var chapters: [ChapterProgress]?
    var chapter: ChapterProgress?
    var duration_seconds: Double?
    var provider: String?
    var path: String?
    var reused: Bool?
    var connected: Bool?
    var models: [String]?
    var verified: [String]?
    var loaded: [String]?
    var ram_mb: Int?
    var fraction: Double?
    var model: String?
    var stage: String?
    var stage_current: Int?
    var stage_total: Int?
    var timestamp: String?
    var elapsed_seconds: Double?
    var active: Int?
    var request_ok: Int?
    var request_failed: Int?
    var input_tokens: Int?
    var output_tokens: Int?
    var cached_tokens: Int?
    var http_status: Int?
    var duration_ms: Int?
    var level: String?
    var task_id: String?
    var format: String?
    var pages: Int?

    var logLine: String {
        [timestamp, level, task_id, stage, provider, model,
         chapter_index.map { "ch. \($0)" }, http_status.map { "HTTP \($0)" },
         duration_ms.map { "\($0) ms" }, message].compactMap { $0 }.joined(separator: " · ")
    }
}

private struct SourceCheck: Decodable {
    let stamp: String
    let passed: Bool
}

private final class DocumentOpenPanelDelegate: NSObject, NSOpenSavePanelDelegate {
    static func shouldEnable(_ url: URL) -> Bool {
        let resolved = url.standardizedFileURL
        if Controller.supportedExtensions.contains(resolved.pathExtension.lowercased()) {
            return true
        }
        let rv = try? resolved.resourceValues(forKeys: [.isDirectoryKey, .isPackageKey])
        return (rv?.isDirectory ?? false) && !(rv?.isPackage ?? false)
    }

    func panel(_ sender: Any, shouldEnable url: URL) -> Bool {
        Self.shouldEnable(url)
    }
}

@MainActor
final class Controller: ObservableObject {
    nonisolated static let supportedExtensions: Set<String> = ["pdf", "epub"]
    static var supportedContentTypes: [UTType] {
        var types: [UTType] = [.pdf, .epub]
        types.append(contentsOf: UTType.types(tag: "epub", tagClass: .filenameExtension, conformingTo: nil))
        for identifier in ["com.apple.ibooks.epub", "org.idpf.epub-folder"] {
            if let type = UTType(identifier) {
                types.append(type)
            }
        }
        var seen = Set<String>()
        return types.filter { seen.insert($0.identifier).inserted }
    }

    let root: URL
    var state: URL { root.appendingPathComponent(".app-state", isDirectory: true) }
    var output: URL { root.appendingPathComponent("output", isDirectory: true) }
    @Published var settings = Settings()
    @Published var jobs: [PDFJob] = []
    @Published var current: UUID?
    @Published var running = false
    @Published private(set) var phase = JobPhase.queued
    @Published private(set) var stageDetail: WorkerEvent?
    @Published private(set) var requestMetrics: WorkerEvent?
    @Published private(set) var recentLogs: [WorkerEvent] = []
    @Published private(set) var actualProvider = ""
    @Published private(set) var actualModel = ""
    var pausing: Bool { phase == .pausing }
    var stopping: Bool { phase == .pausing || phase == .cancelling }
    @Published var message = ""
    @Published var showSettings = false
    @Published var settingsTab = SettingsTab.api
    @Published var sourceChecks = Set<String>()
    @Published var localConnected = false
    @Published var localModels: [String] = []
    @Published var localVerified: [String] = []
    @Published var localLoaded: [String] = []
    @Published var localRamMB: Int = 0
    @Published var managementBusy = false
    @Published var managementMessage = ""
    @Published var managementFraction: Double?
    @Published var dropTarget = false
    @Published var expandedJobs = Set<UUID>()
    @Published var configuringJob: PDFJob?
    @Published var configuringIsNew = false
    @Published var inspectedDoc: InspectedDocInfo?
    @Published var inspectingDoc = false
    private var configurationNotice = ""
    private var terminal: WorkerEvent?
    private var stopFile: URL?
    private var caffeinateProcess: Process?
    private let stateIO = DispatchQueue(label: "local.doc-translate.state", qos: .userInitiated)
    private let controlIO = DispatchQueue(label: "local.doc-translate.control", qos: .userInitiated)
    var finishQuit: ((Bool) -> Void)?
    private var preparationFailed = false
    private var statusPolling = false
    private var activeKind: WorkKind?
    private var preferredJob: UUID?
    private var pendingCancelRemoval: (id: UUID, deleteArtifacts: Bool)?
    private let openPanelDelegate = DocumentOpenPanelDelegate()
    private let interactiveDialogs: Bool

    static func validatePageRanges(_ spec: String, maxPage: Int?) -> (normalized: String?, error: String?) {
        let trimmed = spec.trimmingCharacters(in: .whitespacesAndNewlines)
        if trimmed.isEmpty {
            return (nil, "Vui lòng nhập dải trang (ví dụ: 1-5 hoặc 1-50, 120-150).")
        }
        var intervals: [(Int, Int)] = []
        for rawPart in trimmed.split(separator: ",") {
            let token = rawPart.trimmingCharacters(in: .whitespacesAndNewlines)
            if token.isEmpty { continue }
            let bounds = token.split(separator: "-", omittingEmptySubsequences: false)
            if bounds.count > 2 {
                return (nil, "Dải trang '\(token)' không hợp lệ.")
            }
            guard let start = Int(bounds[0].trimmingCharacters(in: .whitespacesAndNewlines)) else {
                return (nil, "Số trang không hợp lệ: '\(token)'.")
            }
            let end: Int
            if bounds.count == 2 {
                guard let parsedEnd = Int(bounds[1].trimmingCharacters(in: .whitespacesAndNewlines)) else {
                    return (nil, "Số trang không hợp lệ: '\(token)'.")
                }
                end = parsedEnd
            } else {
                end = start
            }
            if start < 1 || end < start {
                return (nil, "Khoảng trang '\(token)' phải theo thứ tự Từ <= Đến và >= 1.")
            }
            if let maxPage, maxPage > 0, end > maxPage {
                return (nil, "Trang \(end) vượt quá tổng số trang (\(maxPage)) của tài liệu.")
            }
            intervals.append((start, end))
        }
        if intervals.isEmpty {
            return (nil, "Vui lòng nhập ít nhất 1 trang hợp lệ.")
        }
        intervals.sort { $0.0 != $1.0 ? $0.0 < $1.0 : $0.1 < $1.1 }
        var merged: [(Int, Int)] = [intervals[0]]
        for item in intervals.dropFirst() {
            let lastIdx = merged.count - 1
            if item.0 <= merged[lastIdx].1 + 1 {
                merged[lastIdx].1 = max(merged[lastIdx].1, item.1)
            } else {
                merged.append(item)
            }
        }
        let normalized = merged.map { $0.0 == $0.1 ? "\($0.0)" : "\($0.0)-\($0.1)" }.joined(separator: ", ")
        return (normalized, nil)
    }

    static func parseChapterRange(_ spec: String, maxChapter: Int) -> Set<Int>? {
        let res = validatePageRanges(spec, maxPage: maxChapter)
        guard let norm = res.normalized, res.error == nil else { return nil }
        var out = Set<Int>()
        for part in norm.split(separator: ",") {
            let tok = part.trimmingCharacters(in: .whitespacesAndNewlines)
            let bits = tok.split(separator: "-")
            if bits.count == 2, let a = Int(bits[0]), let b = Int(bits[1]) {
                for i in a...b { out.insert(i) }
            } else if let a = Int(tok) {
                out.insert(a)
            }
        }
        return out
    }

    static func formatChapterIndices(_ indices: Set<Int>) -> String {
        let sorted = indices.sorted()
        guard !sorted.isEmpty else { return "" }
        var ranges: [(Int, Int)] = [(sorted[0], sorted[0])]
        for val in sorted.dropFirst() {
            if val == ranges[ranges.count - 1].1 + 1 {
                ranges[ranges.count - 1].1 = val
            } else {
                ranges.append((val, val))
            }
        }
        return ranges.map { $0.0 == $0.1 ? "\($0.0)" : "\($0.0)-\($0.1)" }.joined(separator: ", ")
    }

    func openPanelShouldEnable(_ url: URL) -> Bool {
        DocumentOpenPanelDelegate.shouldEnable(url)
    }

    init(root: URL = Bundle.main.bundleURL.deletingLastPathComponent(), autoPollOllama: Bool = true) {
        self.root = root
        self.interactiveDialogs = autoPollOllama
        do {
            try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true,
                                                    attributes: [.posixPermissions: 0o700])
        } catch {
            preparationFailed = true
            message = "Không tạo được thư mục .app-state: \(error.localizedDescription)"
            return
        }

        let settingsFile = state.appendingPathComponent("settings.json")
        if let data = try? Data(contentsOf: settingsFile) {
            do {
                settings = try JSONDecoder().decode(Settings.self, from: data)
            } catch {
                let backup = state.appendingPathComponent("settings.corrupt.json")
                try? FileManager.default.removeItem(at: backup)
                try? FileManager.default.moveItem(at: settingsFile, to: backup)
                settings = Settings()
            }
        }
        settings.providers.removeAll { $0.id == "bilibili-free" }
        let missing = Provider.freePresets.filter { preset in
            !settings.providers.contains(where: { $0.id == preset.id })
        }
        settings.providers.insert(contentsOf: missing, at: 0)
        if !settings.providers.contains(where: { $0.id == "deepseek" }) {
            if let deepinfraIdx = settings.providers.firstIndex(where: { $0.id == "deepinfra" }) {
                settings.providers.insert(
                    Provider(id: "deepseek", name: "DeepSeek API",
                             url: "https://api.deepseek.com/v1", model: "deepseek-chat", qps: 4),
                    at: deepinfraIdx + 1
                )
            }
        }
        if let model = settings.ollamaModel, !LocalModel.allowed.contains(model) {
            settings.ollamaModel = .medium
        }
        if settings.ollamaModel == nil { settings.ollamaModel = .medium }
        if settings.epubMode == nil { settings.epubMode = .dual }
        if settings.route == nil { settings.route = .cloud }
        let workers = settings.ollamaWorkers ?? 1
        settings.ollamaWorkers = min(2, max(1, workers))
        if settings.autoUnloadOllama == nil { settings.autoUnloadOllama = true }

        let queueFile = state.appendingPathComponent("queue.json")
        if let data = try? Data(contentsOf: queueFile) {
            do {
                jobs = try JSONDecoder().decode([PDFJob].self, from: data)
                for index in jobs.indices {
                    if let phase = jobs[index].phase, phase.isWorking || phase == .pausing || phase == .cancelling {
                        jobs[index].phase = jobs[index].result == nil ? .paused : .completed
                    }
                }
                for job in jobs where !job.chapters.isEmpty && job.result == nil {
                    expandedJobs.insert(job.id)
                }
            } catch {
                let backup = state.appendingPathComponent("queue.corrupt.json")
                try? FileManager.default.removeItem(at: backup)
                try? FileManager.default.moveItem(at: queueFile, to: backup)
                jobs = []
            }
        }

        refreshChecks()
        if !settings.providers.contains(where: \.enabled),
           sourceChecks.contains("siliconflow-free"),
           let sfIdx = settings.providers.firstIndex(where: { $0.id == "siliconflow-free" }) {
            settings.providers[sfIdx].enabled = true
            settings.providers[sfIdx].qps = 4
            try? savePrivate(JSONEncoder().encode(settings), to: settingsFile)
        }
        if jobs.contains(where: { $0.result == nil && ($0.chaptersDone > 0 || $0.done > 0) }) {
            message = "Có tài liệu đang dở. Bấm Tiếp tục để dịch tiếp đúng chương còn thiếu."
        }
        if autoPollOllama && pythonURL() != nil {
            manage("ollama-status", silent: true)
        }
    }

    nonisolated private static func writePrivate(_ data: Data, to target: URL) throws {
        let folder = target.deletingLastPathComponent()
        try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: true,
                                                attributes: [.posixPermissions: 0o700])
        let pending = folder.appendingPathComponent(".tmp-" + UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: pending) }
        try data.write(to: pending, options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: pending.path)
        if rename(pending.path, target.path) != 0 {
            let code = errno
            throw NSError(domain: NSPOSIXErrorDomain, code: Int(code),
                          userInfo: [NSLocalizedDescriptionKey: String(cString: strerror(code))])
        }
    }

    func savePrivate(_ data: Data, to target: URL) throws {
        try Self.writePrivate(data, to: target)
        preparationFailed = false
    }

    func keyExists(_ id: String) -> Bool {
        FileManager.default.fileExists(atPath: root.appendingPathComponent("keys/\(id)").path)
    }

    func removeKey(_ id: String) {
        try? FileManager.default.removeItem(at: root.appendingPathComponent("keys/\(id)"))
    }

    var activeCloudSummary: String {
        for p in settings.providers where p.enabled {
            if p.isFreePreset { return p.name }
            if settings.freeOnly && p.cost != .free { continue }
            if !settings.freeOnly && p.cost == .unconfirmed { continue }
            return p.name
        }
        return "SiliconFlow Free"
    }

    var currentRouteSummary: String {
        if (settings.route ?? .cloud) == .ollama {
            return "Dịch trên Mac (Ollama · \(selectedOllamaModel.rawValue))"
        }
        return "API Đám mây (\(activeCloudSummary))"
    }

    func saveSettings(_ draft: Settings, keys: [String: String]) throws {
        var normalized = draft
        normalized.providers.removeAll { $0.id == "bilibili-free" }
        normalized.ollamaWorkers = min(2, max(1, draft.ollamaWorkers ?? 1))
        if normalized.epubMode == nil { normalized.epubMode = .dual }
        if normalized.route == nil { normalized.route = .cloud }
        if normalized.ollamaModel == nil { normalized.ollamaModel = .medium }
        for idx in normalized.providers.indices where !normalized.providers[idx].isFreePreset {
            let pid = normalized.providers[idx].id
            let value = keys[pid, default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
            if !value.isEmpty {
                try savePrivate(JSONEncoder().encode(["url": normalized.providers[idx].url, "key": value]),
                                to: root.appendingPathComponent("keys/\(pid)"))
            }
        }
        try savePrivate(JSONEncoder().encode(normalized), to: state.appendingPathComponent("settings.json"))
        settings = normalized
    }

    func setMode(_ mode: OutputMode) {
        var draft = settings
        draft.mode = mode
        settings.mode = mode
        do { try saveSettings(draft, keys: [:]) }
        catch { message = "Không lưu được chế độ xuất PDF: \(error.localizedDescription)" }
    }

    func setPDFEngine(_ engine: PDFEngine) {
        guard !running else { return }
        var draft = settings
        draft.pdfEngine = engine
        settings.pdfEngine = engine
        var updatedQueued = false
        for idx in jobs.indices where !jobs[idx].isEpub && jobs[idx].result == nil && jobs[idx].canChangePDFEngine {
            jobs[idx].pdfEngine = engine
            updatedQueued = true
        }
        if updatedQueued { saveQueue() }
        do {
            try saveSettings(draft, keys: [:])
            message = "Đã chọn chế độ dịch PDF: \(engine.label)."
        } catch {
            message = "Không lưu được chế độ dịch PDF: \(error.localizedDescription)"
        }
    }

    func setEpubMode(_ epubMode: EpubMode) {
        var draft = settings
        draft.epubMode = epubMode
        settings.epubMode = epubMode
        do { try saveSettings(draft, keys: [:]) }
        catch { message = "Không lưu được chế độ xuất EPUB: \(error.localizedDescription)" }
    }

    func setRoute(_ route: Route) {
        guard !running else { return }
        var draft = settings
        draft.route = route
        if route == .cloud,
           !draft.providers.contains(where: \.enabled),
           let sfIdx = draft.providers.firstIndex(where: { $0.id == "siliconflow-free" }) {
            draft.providers[sfIdx].enabled = true
            draft.providers[sfIdx].qps = max(1, draft.providers[sfIdx].qps)
        }
        // Cập nhật ngay trên giao diện trước khi ghi đĩa để nút chuyển chế độ phản hồi tức thì
        settings = draft
        do {
            try saveSettings(draft, keys: [:])
            if !running {
                message = "Đã chuyển sang chế độ \(currentRouteSummary)."
            }
            if route == .ollama && !running {
                manage("ollama-status", silent: true)
            }
        } catch {
            message = "Không lưu được nguồn dịch: \(error.localizedDescription)"
        }
    }

    func show(_ tab: SettingsTab) {
        settingsTab = tab
        showSettings = true
    }

    private func refreshChecks() {
        let path = state.appendingPathComponent("source-checks.json")
        let records = (try? JSONDecoder().decode([String: SourceCheck].self, from: Data(contentsOf: path))) ?? [:]
        sourceChecks = Set(Provider.freePresets.compactMap { preset in
            guard let proof = records[preset.id], proof.passed && proof.stamp == "1:" + preset.model else {
                return nil
            }
            return preset.id
        })
    }

    var ollamaApp: URL? {
        NSWorkspace.shared.urlForApplication(withBundleIdentifier: "com.ollama.ollama") ??
        ["/Applications/Ollama.app", NSHomeDirectory() + "/Applications/Ollama.app"]
            .map { URL(fileURLWithPath: $0) }.first { FileManager.default.fileExists(atPath: $0.path) }
    }

    var ollamaInstalled: Bool {
        ollamaApp != nil || localConnected ||
        ["/opt/homebrew/bin/ollama", "/usr/local/bin/ollama", NSHomeDirectory() + "/.local/bin/ollama"]
            .contains { FileManager.default.isExecutableFile(atPath: $0) }
    }

    var selectedOllamaModel: LocalModel {
        settings.ollamaModel ?? .medium
    }

    var showsOllamaStatus: Bool {
        settings.route == .ollama || !localLoaded.isEmpty || localRamMB > 0
    }

    var ollamaStatusSummary: String {
        if running && (settings.route ?? .cloud) == .ollama {
            return "Ollama: Đang dịch bằng \(selectedOllamaModel.rawValue) (~7.3 GB RAM)"
        }
        if !localConnected {
            return "Ollama: Chưa bật"
        }
        if !localLoaded.isEmpty {
            let names = localLoaded.joined(separator: ", ")
            if localRamMB > 0 {
                let gb = Double(localRamMB) / 1024.0
                return String(format: "Ollama: Đang chạy · Đang nạp %@ (%.1f GB RAM)", names, gb)
            }
            return "Ollama: Đang chạy · Đang nạp \(names)"
        }
        return "Ollama: Đang chạy · RAM đã giải phóng"
    }

    func startOrOpenOllama() {
        if ollamaInstalled {
            manage("ollama-start")
        } else if let app = ollamaApp {
            NSWorkspace.shared.openApplication(at: app, configuration: NSWorkspace.OpenConfiguration())
        } else if let download = URL(string: "https://ollama.com/download/mac") {
            NSWorkspace.shared.open(download)
        }
    }

    func unloadOllamaRAM(silent: Bool = false) {
        let model = selectedOllamaModel.rawValue
        manage("ollama-stop", value: model, silent: silent)
    }

    func manage(_ action: String, value: String = "", silent: Bool = false) {
        let isBackgroundStatus = silent && action == "ollama-status"
        if isBackgroundStatus {
            guard !statusPolling else { return }
        } else {
            guard !running, !managementBusy else { return }
        }
        guard let python = pythonURL() else {
            if !silent { managementMessage = "Thiếu môi trường pdf2zh_next 2.10.2." }
            return
        }
        if isBackgroundStatus {
            statusPolling = true
        } else {
            managementBusy = true
            managementFraction = nil
        }
        if !silent {
            switch action {
            case "ollama-status": managementMessage = "Đang kiểm tra kết nối Ollama…"
            case "ollama-start": managementMessage = "Đang bật dịch vụ Ollama…"
            case "ollama-stop": managementMessage = "Đang giải phóng RAM Ollama…"
            default: managementMessage = "Đang xử lý…"
            }
        }
        let process = Process()
        process.executableURL = python
        process.arguments = [root.appendingPathComponent("batch_translate.py").path,
                             "--root", root.path, "--action", action, "--value", value]
        readWorker(process, receive: { [weak self] event in
                guard let self else { return }
                switch event.event {
                case "ollama-status":
                    self.localConnected = event.connected ?? false
                    self.localModels = event.models ?? []
                    self.localVerified = event.verified ?? []
                    self.localLoaded = event.loaded ?? []
                    self.localRamMB = event.ram_mb ?? 0
                    if !silent {
                        self.managementMessage = self.localConnected ? "Đã kết nối Ollama." :
                            "Chưa kết nối. Bấm Bật Ollama rồi Làm mới."
                    }
                case "management-done", "management-progress", "error":
                    let msg = event.message ?? ""
                    self.managementMessage = msg
                    self.managementFraction = event.fraction
                    if action == "ollama-stop" || action == "ollama-start" {
                        if !silent && !msg.isEmpty { self.message = msg }
                    }
                default: break
                }
            }, ended: { [weak self] status in
                guard let self else { return }
                if isBackgroundStatus {
                    self.statusPolling = false
                } else {
                    self.managementBusy = false
                    self.managementFraction = nil
                }
                self.refreshChecks()
                if !isBackgroundStatus && status != 0 && self.managementMessage.hasPrefix("Đang ") {
                    self.managementMessage = "Không chạy được thao tác. Kiểm tra trình dịch hoặc kết nối."
                }
                if ["ollama-pull", "ollama-check", "ollama-start", "ollama-stop"].contains(action) {
                    self.manage("ollama-status", silent: true)
                }
            })
    }

    private func saveQueue() {
        let snapshot = jobs
        let target = state.appendingPathComponent("queue.json")
        stateIO.async { [weak self] in
            do {
                try Self.writePrivate(JSONEncoder().encode(snapshot), to: target)
            } catch {
                DispatchQueue.main.async { self?.message = "Không lưu được hàng đợi: \(error.localizedDescription)" }
            }
        }
    }

    private func transition(_ next: JobPhase) {
        guard phase.allows(next) else { return }
        phase = next
        if let index = jobs.firstIndex(where: { $0.id == current }), jobs[index].phase != next {
            jobs[index].phase = next
        }
    }

    func choose() {
        let panel = NSOpenPanel()
        panel.delegate = openPanelDelegate
        panel.allowedContentTypes = []
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.treatsFilePackagesAsDirectories = false
        panel.allowsMultipleSelection = true
        panel.prompt = "Thêm tài liệu"
        let inbox = root.appendingPathComponent("input", isDirectory: true)
        panel.directoryURL = FileManager.default.fileExists(atPath: inbox.path) ? inbox : root
        panel.begin { response in
            if response == .OK { self.add(panel.urls, presentOptionsIfSingle: true) }
        }
    }

    func add(_ urls: [URL], presentOptionsIfSingle: Bool = false) {
        var count = 0
        var duplicateCount = 0
        var unsupportedCount = 0
        var addedJobs: [PDFJob] = []
        for rawURL in urls {
            let url = rawURL.standardizedFileURL
            guard url.isFileURL, Self.supportedExtensions.contains(url.pathExtension.lowercased()) else {
                unsupportedCount += 1
                continue
            }
            let canonicalPath = url.path.precomposedStringWithCanonicalMapping
            guard !jobs.contains(where: { $0.path.precomposedStringWithCanonicalMapping == canonicalPath && $0.result == nil }) else {
                duplicateCount += 1
                continue
            }
            var newJob = PDFJob(path: url.path)
            newJob.langIn = "en"
            newJob.langOut = "vi"
            if !newJob.isEpub {
                newJob.pdfEngine = settings.pdfEngine ?? .fast
            }
            jobs.append(newJob)
            expandedJobs.insert(newJob.id)
            addedJobs.append(newJob)
            count += 1
        }
        if count > 0 { saveQueue() }
        if !running {
            if count > 0 {
                message = "Đã thêm \(count) tài liệu (PDF/EPUB) vào hàng đợi."
            } else if duplicateCount > 0 {
                message = "Tệp này đã có sẵn trong hàng đợi."
            } else if unsupportedCount > 0 {
                message = "Chỉ hỗ trợ tệp .pdf hoặc .epub."
            } else {
                message = "Chọn tệp .pdf hoặc .epub chưa có trong hàng đợi."
            }
        }
        if presentOptionsIfSingle, interactiveDialogs, addedJobs.count == 1, let first = addedJobs.first {
            openOptions(for: first, isNew: true)
        }
    }

    func openOptions(for job: PDFJob, isNew: Bool = false) {
        var seed = job
        if seed.mode == nil { seed.mode = defaultMode(for: seed) }
        if seed.langIn == nil { seed.langIn = "en" }
        if seed.langOut == nil { seed.langOut = "vi" }
        configuringIsNew = isNew
        configuringJob = seed
        inspectedDoc = nil
        inspectDocument(path: seed.path, jobId: seed.id)
    }

    func dismissOptions(cancelNew: Bool = false) {
        if cancelNew, configuringIsNew, let job = configuringJob, job.id != current {
            remove(job.id)
        }
        configuringJob = nil
        configuringIsNew = false
        inspectingDoc = false
    }

    func applyOptions(
        to jobId: UUID,
        langIn: String,
        langOut: String,
        mode: OutputMode,
        pdfEngine: PDFEngine,
        pageRangeSpec: String?,
        selectedChapterIndices: [Int]?,
        totalSourcePages: Int?,
        startImmediately: Bool
    ) {
        guard let index = jobs.firstIndex(where: { $0.id == jobId }) else { return }
        let oldScopeChanged = (jobs[index].pageRangeSpec != pageRangeSpec)
            || (jobs[index].selectedChapterIndices != selectedChapterIndices)
            || (jobs[index].langIn != langIn)
            || (jobs[index].langOut != langOut)
            || (jobs[index].mode != mode)
            || (jobs[index].canChangePDFEngine && jobs[index].pdfEngine != pdfEngine)
        jobs[index].langIn = langIn
        jobs[index].langOut = langOut
        jobs[index].mode = mode
        if jobs[index].canChangePDFEngine {
            jobs[index].pdfEngine = pdfEngine
        }
        jobs[index].pageRangeSpec = pageRangeSpec
        jobs[index].selectedChapterIndices = selectedChapterIndices
        if let totalSourcePages, totalSourcePages > 0 {
            jobs[index].totalSourcePages = totalSourcePages
        }
        if jobs[index].kind == .preview { jobs[index].kind = .full }
        if oldScopeChanged && jobs[index].result != nil {
            jobs[index].result = nil
            jobs[index].bookDir = nil
            jobs[index].primaryFile = nil
            jobs[index].publishedFiles = nil
            jobs[index].reviewPages = nil
            jobs[index].retainedPages = nil
            jobs[index].unresolvedSegments = nil
            jobs[index].kind = nil
            jobs[index].phase = .queued
            jobs[index].done = 0
            jobs[index].total = 0
            jobs[index].chaptersDone = 0
            jobs[index].chaptersTotal = 0
            jobs[index].chapters = []
            jobs[index].progressFraction = nil
            jobs[index].segmentDone = nil
            jobs[index].segmentTotal = nil
            jobs[index].provider = ""
            jobs[index].lastError = nil
        }
        if let info = inspectedDoc, info.path == jobs[index].path, jobs[index].chapters.isEmpty {
            if jobs[index].isEpub {
                if let sel = selectedChapterIndices, !sel.isEmpty {
                    let selSet = Set(sel)
                    jobs[index].chapters = info.chapters.filter { selSet.contains($0.index) }
                } else {
                    jobs[index].chapters = info.chapters
                }
                jobs[index].chaptersTotal = jobs[index].chapters.count
            }
        }
        saveQueue()
        configuringJob = nil
        configuringIsNew = false
        if startImmediately && !running {
            startJob(jobId)
        } else if !running {
            message = "Đã lưu tùy chọn dịch cho \(jobs[index].displayTitle)."
        }
    }

    func inspectDocument(path: String, jobId: UUID? = nil) {
        guard let python = pythonURL() else { return }
        inspectingDoc = true
        let process = Process()
        process.executableURL = python
        process.arguments = [root.appendingPathComponent("batch_translate.py").path,
                             "--root", root.path, "--action", "inspect-doc", "--file", path]
        readWorker(process, receive: { [weak self] event in
            guard let self else { return }
            if event.event == "inspect-doc" {
                let info = InspectedDocInfo(
                    path: event.path ?? path,
                    format: event.format ?? (path.lowercased().hasSuffix(".epub") ? "epub" : "pdf"),
                    pages: event.pages ?? 0,
                    chapters: event.chapters ?? []
                )
                self.inspectedDoc = info
                if let jobId, let idx = self.jobs.firstIndex(where: { $0.id == jobId }), info.pages > 0 {
                    self.jobs[idx].totalSourcePages = info.pages
                    self.saveQueue()
                }
            }
        }, ended: { [weak self] _ in
            self?.inspectingDoc = false
        })
    }

    func remove(_ id: UUID) {
        jobs.removeAll { $0.id == id && $0.id != current }
        expandedJobs.remove(id)
        saveQueue()
    }

    func cancelAndRemoveJob(_ id: UUID, deleteArtifacts: Bool) {
        if running && current == id {
            pendingCancelRemoval = (id, deleteArtifacts)
            cancel()
            return
        }
        guard let idx = jobs.firstIndex(where: { $0.id == id }) else { return }
        let removed = jobs.remove(at: idx)
        expandedJobs.remove(id)
        if deleteArtifacts {
            deleteJobDirectory(removed)
        }
        saveQueue()
        if !running {
            message = deleteArtifacts
                ? "Đã hủy tác vụ và xóa thư mục tạm của \(removed.displayTitle)."
                : "Đã hủy tác vụ và gỡ khỏi hàng đợi (giữ các phần đã xuất)."
        }
    }

    private func deleteJobDirectory(_ job: PDFJob) {
        let candidate = job.bookDir ?? job.result
        guard let dir = candidate else { return }
        let outRoot = output.standardizedFileURL.path
        let targetURL = URL(fileURLWithPath: dir).standardizedFileURL
        guard targetURL.path.hasPrefix(outRoot + "/") else { return }
        stateIO.async {
            try? FileManager.default.removeItem(at: targetURL)
        }
    }

    func skipChapter(jobId: UUID, chapter: ChapterProgress) {
        guard let jobIdx = jobs.firstIndex(where: { $0.id == jobId }) else { return }
        var skips = Set(jobs[jobIdx].skippedChapterIds ?? [])
        skips.insert(chapter.id)
        jobs[jobIdx].skippedChapterIds = Array(skips).sorted()
        if let chIdx = jobs[jobIdx].chapters.firstIndex(where: { $0.id == chapter.id || $0.index == chapter.index }),
           jobs[jobIdx].chapters[chIdx].status != "done" {
            jobs[jobIdx].chapters[chIdx].status = "skipped"
        }
        saveQueue()
        if running && current == jobId, let stopFile {
            let skipListFile = URL(fileURLWithPath: stopFile.path + ".skip")
            let existing = (try? String(contentsOf: skipListFile, encoding: .utf8)) ?? ""
            var lines = Set(existing.split(separator: "\n").map(String.init))
            lines.insert(chapter.id)
            let payload = Data((lines.sorted().joined(separator: "\n") + "\n").utf8)
            controlIO.async {
                try? Self.writePrivate(payload, to: skipListFile)
                if chapter.status == "running" {
                    try? Self.writePrivate(Data("skip:\(chapter.id)".utf8), to: stopFile)
                }
            }
            message = "Đang bỏ qua '\(chapter.title)' và chuyển sang phần tiếp theo…"
        } else if !running {
            message = "Đã đánh dấu bỏ qua '\(chapter.title)'."
        }
    }

    func retryChapter(jobId: UUID, chapter: ChapterProgress) {
        guard !running, let jobIdx = jobs.firstIndex(where: { $0.id == jobId }) else { return }
        jobs[jobIdx].skippedChapterIds?.removeAll { $0 == chapter.id }
        if let chIdx = jobs[jobIdx].chapters.firstIndex(where: { $0.id == chapter.id || $0.index == chapter.index }) {
            jobs[jobIdx].chapters[chIdx].status = "pending"
            jobs[jobIdx].chapters[chIdx].error = nil
        }
        if jobs[jobIdx].result != nil {
            jobs[jobIdx].result = nil
        }
        if jobs[jobIdx].phase == .cancelled || jobs[jobIdx].phase == .failed || jobs[jobIdx].phase == .completed {
            jobs[jobIdx].phase = .paused
        }
        saveQueue()
        preferredJob = jobId
        start(jobs[jobIdx].startedKind ?? .full)
    }

    var hasCompleted: Bool {
        jobs.contains { $0.result != nil && $0.id != current }
    }

    func clearCompleted() {
        let removedIDs = jobs.filter { $0.result != nil && $0.id != current }.map(\.id)
        guard !removedIDs.isEmpty else { return }
        jobs.removeAll { $0.result != nil && $0.id != current }
        for id in removedIDs { expandedJobs.remove(id) }
        saveQueue()
        if !running {
            message = "Đã dọn gọn danh sách trên giao diện (các tệp đã dịch vẫn giữ nguyên trong thư mục output/)."
        }
    }

    func openResults(_ path: String? = nil) {
        do {
            let target: URL
            if let path {
                var isDir: ObjCBool = false
                if FileManager.default.fileExists(atPath: path, isDirectory: &isDir) {
                    target = URL(fileURLWithPath: path, isDirectory: isDir.boolValue)
                } else {
                    message = "Tệp hoặc thư mục không còn tồn tại tại: \(path)"
                    return
                }
            } else {
                target = output
                try FileManager.default.createDirectory(at: target, withIntermediateDirectories: true)
            }
            if !NSWorkspace.shared.open(target) {
                message = "Không mở được kết quả. Kiểm tra thư mục output/ của dự án."
            }
        } catch {
            message = "Không tạo được thư mục kết quả. Kiểm tra quyền ghi của dự án."
        }
    }

    func openDocumentFile(_ filePath: String) {
        let url = URL(fileURLWithPath: filePath)
        guard FileManager.default.fileExists(atPath: url.path) else {
            message = "Chưa tìm thấy tệp: \(url.lastPathComponent)"
            return
        }
        if !NSWorkspace.shared.open(url) {
            message = "Không mở được tệp \(url.lastPathComponent)."
        }
    }

    func pdfForJob(_ job: PDFJob, chapter: ChapterProgress? = nil, dual: Bool = false) -> String? {
        guard !job.isEpub, let mode = job.mode else { return nil }
        let wantsDual = mode == .dual || (mode == .both && dual)
        let stored = chapter?.file ?? (chapter == nil ? job.primaryFile : nil)
        let candidate: String
        if let chapter {
            guard chapter.status == "done", let stored else { return nil }
            let url = URL(fileURLWithPath: stored)
            let expected = chapter.id + (wantsDual ? "-dual.pdf" : ".pdf")
            guard url.lastPathComponent == expected else { return nil }
            if let bookDir = job.bookDir {
                let chapterDirectory = URL(fileURLWithPath: bookDir).appendingPathComponent("chapters")
                guard url.deletingLastPathComponent().standardizedFileURL.path ==
                        chapterDirectory.standardizedFileURL.path else { return nil }
            }
            candidate = url.path
        } else {
            guard let result = job.result, let stored else { return nil }
            let folder = URL(fileURLWithPath: result).standardizedFileURL
            guard URL(fileURLWithPath: stored).deletingLastPathComponent().standardizedFileURL.path == folder.path
            else { return nil }
            let monoSuffix = "-vi-full.pdf"
            let dualSuffix = "-dual-full.pdf"
            if wantsDual && mode == .both && stored.hasSuffix(monoSuffix) {
                let paired = String(stored.dropLast(monoSuffix.count)) + dualSuffix
                let pairedName = URL(fileURLWithPath: paired).lastPathComponent
                let confirmed: [String]
                if let published = job.publishedFiles {
                    confirmed = published
                } else if let data = try? Data(contentsOf: folder.appendingPathComponent("completed.json")),
                          let receipt = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                          let modes = receipt["modes"] as? [String: [String: Any]],
                          let both = modes["both"], both["source"] as? String == job.name {
                    confirmed = both["files"] as? [String] ?? []
                } else {
                    confirmed = []
                }
                guard confirmed.contains(pairedName) else { return nil }
                candidate = paired
            } else {
                guard stored.hasSuffix(wantsDual ? dualSuffix : monoSuffix) else { return nil }
                candidate = stored
            }
        }
        return FileManager.default.fileExists(atPath: candidate) ? candidate : nil
    }

    func openPDF(for job: PDFJob, chapter: ChapterProgress? = nil, dual: Bool = false) {
        guard let file = pdfForJob(job, chapter: chapter, dual: dual) else {
            let isMono = job.mode == .mono || (job.mode == .both && !dual)
            message = isMono ? "Chưa có bản PDF chỉ tiếng Việt cho mục này." :
                "Chưa có tệp PDF đúng chế độ của mục này."
            return
        }
        openDocumentFile(file)
    }

    func startPDFWithCurrentMode(from job: PDFJob) {
        guard !running, !managementBusy, !job.isEpub, job.mode != settings.mode else { return }
        if let matching = jobs.first(where: {
            $0.path == job.path && $0.result == nil && $0.kind == .full &&
                $0.mode == settings.mode && $0.pdfEngine == job.pdfEngine && $0.phase != .cancelled
        }) {
            preferredJob = matching.id
        } else {
            var newJob = PDFJob(path: job.path)
            newJob.mode = settings.mode
            newJob.pdfEngine = job.pdfEngine
            newJob.kind = .full
            newJob.phase = .queued
            jobs.append(newJob)
            preferredJob = newJob.id
            saveQueue()
        }
        start(.full)
    }

    var hasPending: Bool { jobs.contains { $0.result == nil && $0.phase != .cancelled } }
    var hasStarted: Bool { jobs.contains { $0.result == nil && $0.phase != .cancelled && ($0.startedKind != nil || $0.phase == .paused || $0.chaptersDone > 0 || $0.done > 0) } }
    var hasFullAvailable: Bool {
        hasPending || jobs.contains { sample in
            sample.kind == .preview && sample.result != nil && !jobs.contains {
                $0.path == sample.path && $0.kind != .preview
            }
        }
    }

    func startJob(_ id: UUID) {
        guard !running, let job = jobs.first(where: { $0.id == id }) else { return }
        if job.phase == .cancelled {
            if let idx = jobs.firstIndex(where: { $0.id == id }) { jobs[idx].phase = .paused }
        }
        preferredJob = id
        start(job.startedKind ?? .full)
    }

    func start(_ requested: WorkKind? = nil) {
        guard !running else { return }
        if managementBusy {
            message = "Đang chạy tác vụ kiểm tra/tải model. Vui lòng chờ vài giây rồi bấm lại."
            return
        }
        if requested == .full {
            let previous = jobs
            for sample in previous where sample.kind == .preview && sample.result != nil {
                if !jobs.contains(where: { $0.path == sample.path && $0.kind != .preview }) {
                    var fullJob = PDFJob(path: sample.path)
                    fullJob.pdfEngine = sample.pdfEngine
                    jobs.append(fullJob)
                    expandedJobs.insert(fullJob.id)
                }
            }
            if jobs.count != previous.count { saveQueue() }
        }
        guard hasPending else { return }
        activeKind = requested ?? jobs.first { $0.result == nil && $0.phase != .cancelled && $0.startedKind != nil }?.startedKind ?? .full
        running = true
        startCaffeinate()
        next()
    }

    func pause() {
        requestStop(cancel: false)
    }

    func cancel() {
        requestStop(cancel: true)
    }

    func retry(_ id: UUID) {
        guard !running, let index = jobs.firstIndex(where: { $0.id == id && $0.result == nil }) else { return }
        if jobs[index].phase == .cancelled { jobs[index].phase = .paused }
        preferredJob = id
        start(jobs[index].startedKind)
    }

    private func requestStop(cancel: Bool) {
        guard running, let stopFile, phase != .cancelling, cancel || !pausing else { return }
        let previous = phase
        let next: JobPhase = cancel ? .cancelling : .pausing
        guard phase.allows(next) else { return }
        transition(next)
        message = next.label
        let data = cancel ? Data("cancel".utf8) : Data()
        controlIO.async { [weak self] in
            do { try Self.writePrivate(data, to: stopFile) }
            catch {
                DispatchQueue.main.async {
                    guard let self, self.stopFile == stopFile, self.phase == next else { return }
                    self.phase = previous
                    self.message = "Không lưu được yêu cầu dừng. Kiểm tra quyền ghi và dung lượng trống."
                    if let reply = self.finishQuit {
                        self.finishQuit = nil
                        reply(false)
                    }
                }
            }
        }
    }

    private func pythonURL() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let locations = [home.appendingPathComponent(".local/bin/pdf2zh_next"),
                         URL(fileURLWithPath: "/opt/homebrew/bin/pdf2zh_next"),
                         URL(fileURLWithPath: "/usr/local/bin/pdf2zh_next")]
        for cli in locations {
            guard let file = try? FileHandle(forReadingFrom: cli) else { continue }
            defer { try? file.close() }
            guard let header = try? file.read(upToCount: 1024),
                  let line = String(decoding: header, as: UTF8.self).split(separator: "\n").first,
                  line.hasPrefix("#!") else { continue }
            let interpreter = String(line.dropFirst(2))
            if FileManager.default.isExecutableFile(atPath: interpreter) {
                return URL(fileURLWithPath: interpreter)
            }
        }
        return nil
    }

    private func defaultMode(for job: PDFJob) -> OutputMode {
        if job.isEpub {
            return (settings.epubMode ?? .dual).outputMode
        }
        return settings.mode
    }

    private func next() {
        let preferredIndex = jobs.firstIndex { $0.id == preferredJob && pendingInRun($0) }
        preferredJob = nil
        guard let index = preferredIndex ?? jobs.firstIndex(where: pendingInRun) else {
            endRun()
            return
        }
        guard let python = pythonURL() else {
            message = "Thiếu môi trường Python của dự án. Cài lại theo hướng dẫn cài đặt rồi mở ứng dụng."
            endRun()
            return
        }
        let mode = jobs[index].mode ?? defaultMode(for: jobs[index])
        let previouslyStarted = jobs[index].startedKind != nil
        jobs[index].mode = mode
        jobs[index].kind = activeKind
        expandedJobs.insert(jobs[index].id)
        let job = jobs[index]
        current = job.id
        phase = job.phase ?? (previouslyStarted ? .paused : .queued)
        if phase.isWorking { phase = .paused }
        transition(phase == .queued ? .preparing : .resuming)
        saveQueue()
        requestMetrics = nil
        stageDetail = nil
        actualProvider = ""
        actualModel = ""
        configurationNotice = ""
        terminal = nil
        message = job.isEpub
            ? "Đang đọc cấu trúc chương EPUB và kiểm tra tiến độ đã lưu…"
            : "Đang đọc mục lục PDF và kiểm tra tiến độ các chương…"
        let stop = state.appendingPathComponent("pause-" + UUID().uuidString)
        stopFile = stop
        let process = Process()
        process.executableURL = python
        var cliArgs = [
            root.appendingPathComponent("batch_translate.py").path,
            "--task-id", job.id.uuidString,
            "--ui-owner", String(ProcessInfo.processInfo.processIdentifier),
            "--root", root.path,
            "--file", job.path,
            "--output-mode", mode.rawValue,
        ]
        if !job.isEpub {
            cliArgs += ["--pdf-engine", job.pdfEngine.rawValue]
        }
        cliArgs += [
            "--stop", stop.path,
            "--route", (settings.route ?? .cloud).rawValue,
        ]
        if let langIn = job.langIn, !langIn.isEmpty {
            cliArgs += ["--lang-in", langIn]
        }
        if let langOut = job.langOut, !langOut.isEmpty {
            cliArgs += ["--lang-out", langOut]
        }
        if !job.isEpub, let pagesSpec = job.pageRangeSpec, !pagesSpec.isEmpty, job.kind != .preview {
            cliArgs += ["--pages", pagesSpec]
        }
        if job.isEpub, let selChaps = job.selectedChapterIndices, !selChaps.isEmpty, job.kind != .preview {
            cliArgs += ["--chapters", selChaps.sorted().map(String.init).joined(separator: ",")]
        }
        if let skips = job.skippedChapterIds, !skips.isEmpty {
            cliArgs += ["--skip-chapters", skips.joined(separator: ",")]
        }
        if job.kind == .preview { cliArgs.append("--preview") }
        process.arguments = cliArgs
        let settingsSnapshot = settings
        let settingsFile = state.appendingPathComponent("settings.json")
        readWorker(process, prepare: {
            try Self.writePrivate(JSONEncoder().encode(settingsSnapshot), to: settingsFile)
        }, receive: { [weak self] event in
            self?.receive(event, job: job.id)
        }, ended: { [weak self] status in
            self?.workerEnded(job: job.id, status: status)
        })
    }

    private func pendingInRun(_ job: PDFJob) -> Bool {
        job.result == nil && job.phase != .cancelled && (job.startedKind == nil || job.startedKind == activeKind)
    }

    private func readWorker(_ process: Process, prepare: @escaping () throws -> Void = {},
                            receive: @escaping @MainActor (WorkerEvent) -> Void,
                            ended: @escaping @MainActor (Int32) -> Void) {
        let pipe = Pipe()
        process.currentDirectoryURL = root
        process.standardOutput = pipe
        process.standardError = FileHandle.nullDevice
        process.standardInput = FileHandle.nullDevice
        stateIO.async {
            let exitGroup = DispatchGroup()
            exitGroup.enter()
            process.terminationHandler = { _ in exitGroup.leave() }
            do {
                try prepare()
                try process.run()
            } catch {
                process.terminationHandler = nil
                exitGroup.leave()
                try? pipe.fileHandleForWriting.close()
                try? pipe.fileHandleForReading.close()
                DispatchQueue.main.async { ended(-1) }
                return
            }
            try? pipe.fileHandleForWriting.close()
            let handle = pipe.fileHandleForReading
            DispatchQueue.global(qos: .userInitiated).async {
                var pending = Data()
                let decoder = JSONDecoder()
                while true {
                    let bytes = handle.availableData
                    if bytes.isEmpty { break }
                    pending.append(bytes)
                    while let end = pending.firstIndex(of: 10) {
                        let line = Data(pending.prefix(upTo: end))
                        pending.removeFirst(pending.distance(from: pending.startIndex, to: end) + 1)
                        if let event = try? decoder.decode(WorkerEvent.self, from: line) {
                            DispatchQueue.main.async { receive(event) }
                        }
                    }
                }
                try? handle.close()
                exitGroup.wait()
                let status = process.terminationStatus
                DispatchQueue.main.async { ended(status) }
            }
        }
    }

    private func applyChapterUpdate(_ chapter: ChapterProgress, to jobIndex: Int) {
        if let idx = jobs[jobIndex].chapters.firstIndex(where: { $0.id == chapter.id || $0.index == chapter.index }) {
            jobs[jobIndex].chapters[idx] = chapter
        } else {
            jobs[jobIndex].chapters.append(chapter)
            jobs[jobIndex].chapters.sort { $0.index < $1.index }
        }
    }

    private func receive(_ event: WorkerEvent, job: UUID) {
        guard current == job, let index = jobs.firstIndex(where: { $0.id == job }) else { return }
        switch event.event {
        case "log":
            if recentLogs.count >= 240 { recentLogs.removeFirst(40) }
            recentLogs.append(event)
            return
        case "metrics":
            requestMetrics = event
            return
        case "stage":
            if !stopping, let raw = event.stage, let next = JobPhase(rawValue: raw) {
                transition(next)
                stageDetail = event
                message = event.message ?? next.label
            }
            if let name = event.provider { actualProvider = name }
            if let model = event.model { actualModel = model }
            return
        default: break
        }
        let isEpub = jobs[index].isEpub
        if let done = event.done { jobs[index].done = done }
        if let total = event.total { jobs[index].total = total }
        if let chDone = event.chapters_done { jobs[index].chaptersDone = chDone }
        if let chTotal = event.chapters_total { jobs[index].chaptersTotal = chTotal }
        if let frac = event.fraction { jobs[index].progressFraction = min(1.0, max(0.0, frac)) }
        if let sDone = event.segment_done { jobs[index].segmentDone = sDone }
        if let sTot = event.segment_total { jobs[index].segmentTotal = sTot }
        if let bookDir = event.book_dir { jobs[index].bookDir = bookDir }
        if let path = event.path, event.event == "paused" || event.event == "done" {
            jobs[index].bookDir = path
        }
        if let primary = event.primary_file { jobs[index].primaryFile = primary }
        if let provider = event.provider {
            jobs[index].provider = provider
            actualProvider = provider
        }
        if let model = event.model { actualModel = model }
        if let chapters = event.chapters {
            jobs[index].chapters = chapters
            expandedJobs.insert(job)
        }
        if let chapter = event.chapter {
            applyChapterUpdate(chapter, to: index)
        }

        switch event.event {
        case "plan":
            saveQueue()
        case "chapter":
            saveQueue()
        case "progress":
            if !stopping && (isEpub || stageDetail == nil) {
                let chIdx = event.chapter_index ?? (jobs[index].chaptersDone + 1)
                let chTot = max(1, jobs[index].chaptersTotal)
                let title = event.chapter_title ?? ""
                if isEpub {
                    var detail = ""
                    if let sDone = jobs[index].segmentDone, let sTot = jobs[index].segmentTotal, sTot > 0 {
                        let pct = (jobs[index].progressFraction ?? (Double(sDone) / Double(sTot))) * 100.0
                        detail = String(format: " — %d/%d đoạn (%.1f%%)", sDone, sTot, pct)
                    } else if let frac = jobs[index].progressFraction {
                        detail = String(format: " — %.1f%%", frac * 100.0)
                    }
                    message = title.isEmpty
                        ? "Đang dịch EPUB chương \(chIdx)/\(chTot)\(detail)…"
                        : "Đang dịch EPUB chương \(chIdx)/\(chTot): \(title)\(detail)…"
                } else if let end = event.through {
                    let first = jobs[index].done + 1
                    let pageSpan = first == end ? "trang \(end)" : "trang \(first)–\(end)"
                    message = title.isEmpty
                        ? "Đang dịch chương \(chIdx)/\(chTot) (\(pageSpan))…"
                        : "Đang dịch chương \(chIdx)/\(chTot): \(title) (\(pageSpan))…"
                }
            }
        case "checkpoint":
            saveQueue()
            if !stopping {
                let chDone = jobs[index].chaptersDone
                let chTot = jobs[index].chaptersTotal
                message = isEpub
                    ? "Đã xong \(chDone)/\(chTot) chương EPUB — bấm Mở file để đọc trước trên Apple Books."
                    : "Đã xong \(chDone)/\(chTot) chương PDF — có thể bấm Mở đọc ngay chương vừa xong."
            }
        case "skip":
            configurationNotice = event.message ?? ""
            if !stopping { message = configurationNotice }
        case "notice":
            if !stopping { message = event.message ?? "" }
        case "done", "paused", "cancelled", "error":
            terminal = event
        default:
            break
        }
    }

    private func workerEnded(job: UUID, status: Int32) {
        guard current == job else { return }
        if let stopFile {
            let skipListFile = URL(fileURLWithPath: stopFile.path + ".skip")
            controlIO.async {
                try? FileManager.default.removeItem(at: stopFile)
                try? FileManager.default.removeItem(at: skipListFile)
            }
        }
        stopFile = nil
        if let removal = pendingCancelRemoval, removal.id == job {
            pendingCancelRemoval = nil
            transition(.cancelled)
            if let index = jobs.firstIndex(where: { $0.id == job }) {
                let removed = jobs.remove(at: index)
                expandedJobs.remove(job)
                if removal.deleteArtifacts {
                    deleteJobDirectory(removed)
                }
                message = removal.deleteArtifacts
                    ? "Đã hủy tác vụ đang chạy và xóa thư mục tạm."
                    : "Đã hủy tác vụ đang chạy (giữ các phần đã xuất)."
            }
            saveQueue()
            endRun()
            return
        }
        let stoppingQueue = stopping
        if let terminal, terminal.event == "done",
           let index = jobs.firstIndex(where: { $0.id == job }), let path = terminal.path {
            transition(.completed)
            jobs[index].result = path
            jobs[index].bookDir = path
            jobs[index].progressFraction = 1
            jobs[index].lastError = nil
            if let primary = terminal.primary_file { jobs[index].primaryFile = primary }
            jobs[index].publishedFiles = terminal.merged_files
            jobs[index].reviewPages = terminal.pages_to_review
            jobs[index].retainedPages = terminal.source_retained_pages
            jobs[index].unresolvedSegments = terminal.unresolved_segments
            expandedJobs.remove(job)
            saveQueue()
            if !stoppingQueue && jobs.contains(where: pendingInRun) { next(); return }
            message = hasPending ? "Đã tạm dừng hàng đợi. Bấm Tiếp tục khi sẵn sàng." :
                (terminal.reused == true ? "Đã có bản dịch đầy đủ tương thích." : "Đã xuất bản dịch.")
            endRun()
            return
        } else if terminal?.event == "cancelled" {
            transition(.cancelled)
            message = "Đã hủy tác vụ và giữ các chương đã lưu. Có thể chọn Tiếp tục từ checkpoint hoặc gỡ tài liệu khỏi hàng đợi."
        } else if terminal?.event == "paused" {
            if phase.isWorking { transition(.pausing) }
            transition(phase == .cancelling ? .cancelled : .paused)
            message = "Đã tạm dừng và lưu tiến độ từng chương vào progress.json. Bấm Tiếp tục khi sẵn sàng."
        } else {
            transition(.failed)
            let detail = terminal?.message ?? "Trình dịch đã dừng (mã \(status)). Bấm Tiếp tục để khôi phục checkpoint."
            if let index = jobs.firstIndex(where: { $0.id == job }) { jobs[index].lastError = detail }
            message = configurationNotice.isEmpty ? detail : detail + " " + configurationNotice + "."
        }
        saveQueue()
        endRun()
    }

    private func startCaffeinate() {
        guard settings.unattendedMode ?? false else { return }
        if let existing = caffeinateProcess, existing.isRunning { return }
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/caffeinate")
        proc.arguments = ["-i", "-w", String(ProcessInfo.processInfo.processIdentifier)]
        try? proc.run()
        caffeinateProcess = proc
    }

    private func stopCaffeinate() {
        if let proc = caffeinateProcess, proc.isRunning {
            proc.terminate()
        }
        caffeinateProcess = nil
    }

    private func endRun() {
        stopCaffeinate()
        current = nil
        activeKind = nil
        running = false
        let reply = finishQuit
        finishQuit = nil
        if let reply {
            stateIO.async { DispatchQueue.main.async { reply(true) } }
            return
        }
        if (settings.route ?? .cloud) == .ollama {
            manage("ollama-status", silent: true)
        }
    }

    func exportLog() {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "translation.jsonl"
        panel.allowedContentTypes = [.text]
        let logDir = root.appendingPathComponent("logs", isDirectory: true)
        panel.begin { [weak self] result in
            guard result == .OK, let target = panel.url, let self else { return }
            self.stateIO.async {
                do {
                    let names = ["translation.jsonl.3", "translation.jsonl.2", "translation.jsonl.1", "translation.jsonl"]
                    var content = Data()
                    for name in names {
                        if let piece = try? Data(contentsOf: logDir.appendingPathComponent(name)) { content.append(piece) }
                    }
                    try Self.writePrivate(content, to: target)
                } catch {
                    DispatchQueue.main.async { self.message = "Không xuất được log: \(error.localizedDescription)" }
                }
            }
        }
    }
}

@MainActor
private final class LivePanelOptions: ObservableObject {
    @Published var showingLogs = false
    @Published var errorsOnly = false
    @Published var confirmCancelJob: PDFJob?
}

struct MainView: View {
    @ObservedObject var controller: Controller
    @StateObject private var panelOptions = LivePanelOptions()

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(alignment: .firstTextBaseline) {
                Text("Dịch tài liệu").font(.largeTitle.bold())
                Spacer()
                Button {
                    controller.show(controller.settings.route == .ollama ? .local : .api)
                } label: {
                    Label("Cài đặt", systemImage: "gearshape")
                }
                .disabled(controller.running)
                .accessibilityIdentifier("open-settings")
            }

            Button(action: controller.choose) {
                HStack(spacing: 13) {
                    Image(systemName: "doc.badge.plus").font(.title2)
                    VStack(alignment: .leading, spacing: 3) {
                        Text("Thả PDF hoặc EPUB vào đây").font(.headline)
                        Text("Hoặc bấm để chọn tệp")
                            .foregroundStyle(.secondary)
                    }
                    Spacer()
                }
                .padding(14).frame(maxWidth: .infinity)
                .background(controller.dropTarget ? Color.accentColor.opacity(0.14) : Color.secondary.opacity(0.07),
                            in: RoundedRectangle(cornerRadius: 10))
                .overlay(RoundedRectangle(cornerRadius: 10)
                    .strokeBorder(controller.dropTarget ? Color.accentColor : Color.secondary.opacity(0.45),
                                  style: StrokeStyle(lineWidth: 1, dash: [5, 4])))
                .contentShape(Rectangle())
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("pdf-drop-target")

            HStack(spacing: 10) {
                routeSwitcher
                    .fixedSize(horizontal: true, vertical: false)
                    .disabled(controller.running)

                Spacer()
                Button {
                    controller.openResults()
                } label: {
                    Label("Thư mục xuất", systemImage: "folder")
                }
            }
            if controller.showsOllamaStatus {
                ollamaBanner
            }

            HStack(spacing: 12) {
                Picker("Dịch PDF", selection: Binding(get: { controller.settings.pdfEngine ?? .fast },
                                                      set: controller.setPDFEngine)) {
                    ForEach(PDFEngine.allCases) { Text($0.shortLabel).tag($0) }
                }
                .fixedSize()
                .disabled(controller.running)
                .accessibilityIdentifier("pdf-engine-mode")

                Picker("PDF", selection: Binding(get: { controller.settings.mode }, set: controller.setMode)) {
                    ForEach(OutputMode.allCases) { Text($0.label).tag($0) }
                }
                .fixedSize()
                .disabled(controller.running)
                .accessibilityIdentifier("output-mode")

                Picker("EPUB", selection: Binding(get: { controller.settings.epubMode ?? .dual },
                                                  set: controller.setEpubMode)) {
                    ForEach(EpubMode.allCases) { Text($0.label).tag($0) }
                }
                .fixedSize()
                .disabled(controller.running)
                .accessibilityIdentifier("epub-output-mode")

                Spacer()
            }

            if !controller.jobs.isEmpty {
                HStack {
                    Text("Tài liệu (\(controller.jobs.count))")
                        .font(.subheadline.weight(.semibold))
                        .foregroundStyle(.secondary)
                    Spacer()
                    if controller.hasCompleted {
                        Button("Dọn mục đã xong") {
                            controller.clearCompleted()
                        }
                        .buttonStyle(.plain)
                        .font(.caption.weight(.medium))
                        .foregroundStyle(Color.accentColor)
                    }
                }
                .padding(.bottom, -6)
            }

            if controller.jobs.isEmpty {
                VStack(spacing: 8) {
                    Image(systemName: "books.vertical").font(.title2)
                    Text("Chưa có tài liệu PDF hoặc EPUB trong hàng đợi")
                }
                .foregroundStyle(.secondary)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(alignment: .leading, spacing: 10) {
                        ForEach(controller.jobs) { job in
                            jobCard(job)
                                .padding(12)
                                .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 10))
                                .overlay(
                                    RoundedRectangle(cornerRadius: 10)
                                        .strokeBorder(Color.secondary.opacity(0.18), lineWidth: 1)
                                )
                        }
                    }
                    .padding(.vertical, 2)
                }
            }

            Divider()
            if controller.running || controller.requestMetrics != nil {
                liveProgress
            }
            DisclosureGroup("Nhật ký dịch", isExpanded: $panelOptions.showingLogs) {
                logPanel
            }
            HStack(spacing: 16) {
                Text(controller.message).foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .accessibilityIdentifier("run-status")
                if controller.running {
                    Button("Tạm dừng", action: controller.pause)
                        .disabled(controller.stopping)
                        .accessibilityIdentifier("pause-task")
                    Button("Hủy tác vụ", role: .destructive) {
                        panelOptions.confirmCancelJob = controller.jobs.first { $0.id == controller.current }
                    }
                    .disabled(controller.phase == .cancelling)
                } else if controller.hasStarted {
                    Button("Tiếp tục") { controller.start() }
                        .buttonStyle(.borderedProminent)
                    if let pausedJob = controller.jobs.first(where: { $0.result == nil && $0.phase != .cancelled }) {
                        Button("Hủy tác vụ", role: .destructive) {
                            panelOptions.confirmCancelJob = pausedJob
                        }
                    }
                } else {
                    Button("Thử trước") { controller.start(.preview) }
                        .disabled(!controller.hasPending)
                        .help("Dịch thử 5 trang đầu (PDF) hoặc chương đầu tiên (EPUB)")
                    Button("Dịch") { controller.start(.full) }
                        .buttonStyle(.borderedProminent)
                        .disabled(!controller.hasFullAvailable)
                }
            }
            .frame(minHeight: 38)
        }
        .padding(22)
        .frame(minWidth: 790, minHeight: 540)
        .onDrop(of: [.fileURL], isTargeted: $controller.dropTarget, perform: drop)
        .sheet(isPresented: $controller.showSettings) { SettingsView(controller: controller) }
        .sheet(item: $controller.configuringJob) { job in
            JobOptionsSheet(controller: controller, job: job, isNew: controller.configuringIsNew)
        }
        .confirmationDialog(
            "Hủy tác vụ \(panelOptions.confirmCancelJob?.displayTitle ?? "")?",
            isPresented: Binding(
                get: { panelOptions.confirmCancelJob != nil },
                set: { if !$0 { panelOptions.confirmCancelJob = nil } }
            ),
            presenting: panelOptions.confirmCancelJob
        ) { targetJob in
            Button("Hủy & Giữ các phần đã xuất") {
                controller.cancelAndRemoveJob(targetJob.id, deleteArtifacts: false)
            }
            Button("Hủy & Xóa luôn thư mục tạm", role: .destructive) {
                controller.cancelAndRemoveJob(targetJob.id, deleteArtifacts: true)
            }
            Button("Quay lại", role: .cancel) {}
        } message: { _ in
            Text("Chọn giữ lại các chương/trang đã xuất xong hoặc xóa luôn thư mục tạm và gỡ khỏi hàng đợi.")
        }
    }

    private var liveProgress: some View {
        let stage = controller.stageDetail
        let metrics = controller.requestMetrics
        let name = [controller.actualProvider, controller.actualModel].filter { !$0.isEmpty }.joined(separator: " · ")
        let job = controller.jobs.first { $0.id == controller.current }
        let stageLabel = controller.stopping || !controller.running
            ? controller.phase.label : stage?.message ?? controller.phase.label
        let waiting = controller.running && !controller.stopping && controller.phase != .retrying
            && (metrics?.active ?? 0) > 0
        let status = waiting ? stageLabel + " · Đang chờ API" : stageLabel
        let finished = job?.chapters.filter { $0.status == "done" && ($0.durationSeconds ?? 0) > 0 } ?? []
        let finishedPages = finished.reduce(0) { $0 + $1.pages }
        let spent = finished.reduce(0.0) { $0 + ($1.durationSeconds ?? 0) }
        let remaining = max(0, (job?.total ?? 0) - finishedPages)
        return VStack(alignment: .leading, spacing: 4) {
            HStack {
                Text(status).fontWeight(.medium)
                if !name.isEmpty { Text(name).foregroundStyle(.secondary).lineLimit(1) }
                Spacer()
                if let elapsed = metrics?.elapsed_seconds {
                    Text(Duration.seconds(elapsed).formatted(.time(pattern: .hourMinuteSecond)))
                }
                if controller.running && !controller.stopping && finished.count >= 2 && remaining > 0 {
                    let eta = Duration.seconds(spent * Double(remaining) / Double(finishedPages))
                    Text("Còn khoảng \(eta.formatted(.time(pattern: .hourMinuteSecond)))")
                }
            }
            if controller.running, !controller.stopping, let count = stage?.stage_current,
               let total = stage?.stage_total, total > 0 {
                ProgressView(value: Double(count), total: Double(total)) {
                    Text("\(count)/\(total) \(stage?.stage == "translating" ? "đoạn trong chương" : "mục trong giai đoạn")")
                }
            }
            if let metrics {
                let elapsed = metrics.elapsed_seconds ?? 0
                let requests = metrics.request_ok ?? 0
                HStack {
                    Text("Request: \(requests) thành công · \(metrics.request_failed ?? 0) lỗi · \(metrics.active ?? 0) đang xử lý")
                    Spacer()
                    if elapsed >= 5 && requests > 0 {
                        Text(String(format: "%.1f request/phút", Double(requests) / elapsed * 60))
                    }
                }
                HStack {
                    if let input = metrics.input_tokens {
                        Text("Token: \(input) vào · \(metrics.output_tokens.map(String.init) ?? "—") ra · \(metrics.cached_tokens.map(String.init) ?? "—") cache")
                    }
                    if let job, let done = job.segmentDone, let total = job.segmentTotal {
                        Text("EPUB: \(done)/\(total) đoạn")
                    }
                    Spacer()
                    if let stamp = [stage?.timestamp, metrics.timestamp].compactMap({ $0 }).max() {
                        Text(stamp).monospacedDigit()
                    }
                }
            }
        }
        .font(.caption)
        .foregroundStyle(.secondary)
        .accessibilityIdentifier("live-progress")
    }

    private var logPanel: some View {
        let lines = controller.recentLogs.filter {
            !panelOptions.errorsOnly || ["WARNING", "ERROR"].contains($0.level ?? "")
        }
        return VStack(alignment: .leading, spacing: 6) {
            HStack {
                Toggle("Lọc cảnh báo và lỗi", isOn: $panelOptions.errorsOnly)
                Spacer()
                Button("Sao chép") {
                    NSPasteboard.general.clearContents()
                    NSPasteboard.general.setString(lines.map(\.logLine).joined(separator: "\n"), forType: .string)
                }
                .disabled(lines.isEmpty)
                Button("Xuất nhật ký", action: controller.exportLog)
            }
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 4) {
                    ForEach(Array(lines.reversed().enumerated()), id: \.offset) { _, line in
                        Text(line.logLine)
                            .font(.system(.caption2, design: .monospaced))
                            .foregroundStyle(line.level == "ERROR" ? .red : .secondary)
                            .textSelection(.enabled)
                    }
                }
            }
            .frame(maxHeight: 118)
        }
        .padding(.vertical, 4)
    }

    var routeSwitcher: some View {
        let activeRoute = controller.settings.route ?? .cloud
        return HStack(spacing: 3) {
            routeButton(
                route: .cloud,
                title: "Đám mây",
                icon: "cloud.fill",
                isSelected: activeRoute == .cloud
            )
            routeButton(
                route: .ollama,
                title: "Ollama trên Mac",
                icon: "desktopcomputer",
                isSelected: activeRoute == .ollama
            )
        }
        .padding(3)
        .background(Color.secondary.opacity(0.14), in: RoundedRectangle(cornerRadius: 8))
        .accessibilityIdentifier("route-switcher")
    }

    @ViewBuilder
    func routeButton(route: Route, title: String, icon: String, isSelected: Bool) -> some View {
        Button {
            controller.setRoute(route)
        } label: {
            HStack(spacing: 5) {
                Image(systemName: icon)
                    .font(.caption.weight(.semibold))
                Text(title)
                    .font(.callout.weight(isSelected ? .semibold : .regular))
                    .lineLimit(1)
            }
            .padding(.horizontal, 11)
            .padding(.vertical, 5)
            .foregroundStyle(isSelected ? Color.white : Color.primary)
            .background(
                isSelected ? Color.accentColor : Color.clear,
                in: RoundedRectangle(cornerRadius: 6)
            )
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .accessibilityIdentifier("route-\(route.rawValue)")
    }

    var ollamaBanner: some View {
        HStack(spacing: 10) {
            Circle()
                .fill(controller.localConnected ? Color.green : Color.orange)
                .frame(width: 9, height: 9)
            Text(controller.ollamaStatusSummary)
                .font(.callout)
                .foregroundStyle(.primary)
            Spacer()
            if !controller.localConnected {
                Button("Bật Ollama") { controller.startOrOpenOllama() }
                    .controlSize(.small)
                    .disabled(controller.running || controller.managementBusy)
            } else {
                Button("Giải phóng RAM") { controller.unloadOllamaRAM() }
                    .controlSize(.small)
                    .disabled(controller.running || controller.managementBusy)
                    .help("Chạy lệnh ollama stop \(controller.selectedOllamaModel.rawValue) để giải phóng RAM")
            }
            Button {
                controller.manage("ollama-status")
            } label: {
                Image(systemName: "arrow.clockwise")
            }
            .controlSize(.small)
            .disabled(controller.running || controller.managementBusy)
            .help("Kiểm tra lại trạng thái Ollama")
        }
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(Color.secondary.opacity(0.08), in: RoundedRectangle(cornerRadius: 8))
    }

    @ViewBuilder
    func statusBadge(_ job: PDFJob) -> some View {
        let isRunning = controller.current == job.id
        let isDone = job.result != nil
        let isPreview = job.kind == .preview
        if let badge = job.reviewBadge {
            Label(badge, systemImage: "exclamationmark.triangle")
                .font(.caption.weight(.semibold))
                .foregroundStyle(.orange)
        } else if isDone {
            let text = isPreview ? "Bản thử · Đã xuất" : "Hoàn tất"
            Text(text)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.green)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Color.green.opacity(0.14), in: Capsule())
        } else if isRunning {
            let text = controller.phase.label
            Text(text)
                .font(.caption.weight(.semibold))
                .foregroundStyle(Color.accentColor)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Color.accentColor.opacity(0.15), in: Capsule())
        } else if let phase = job.phase, phase != .queued {
            let text = phase.label
            Text(text)
                .font(.caption.weight(.semibold))
                .foregroundStyle(.orange)
                .padding(.horizontal, 8)
                .padding(.vertical, 2)
                .background(Color.orange.opacity(0.15), in: Capsule())
        }
    }

    @ViewBuilder
    func jobCard(_ job: PDFJob) -> some View {
        let isRunning = controller.current == job.id
        let isDone = job.result != nil
        let isPausedOrPartial = !isRunning && !isDone && (
            job.phase == .paused || job.startedKind != nil || job.chaptersDone > 0 || job.done > 0
        )
        let folderTarget: String? = job.bookDir ?? job.result
        VStack(alignment: .leading, spacing: 7) {
            HStack(spacing: 8) {
                Text(job.displayTitle)
                    .font(.headline)
                    .lineLimit(1)
                    .help(job.path)
                statusBadge(job)
                if let langTag = job.languageBadge {
                    Text(langTag)
                        .font(.caption2.weight(.semibold))
                        .padding(.horizontal, 6)
                        .padding(.vertical, 2)
                        .background(Color.secondary.opacity(0.12), in: RoundedRectangle(cornerRadius: 4))
                }
                if let scope = job.scopeSummary {
                    Text(scope)
                        .font(.caption)
                        .foregroundStyle(.secondary)
                }
                Spacer(minLength: 6)
            }

            if isDone, let pages = job.reviewPages, !pages.isEmpty {
                let retained = job.retainedPages ?? []
                let summary = retained.isEmpty
                    ? "Cần đối chiếu trang gốc \(pages.map(String.init).joined(separator: ", "))."
                    : "Giữ một phần hoặc toàn bộ bản gốc ở trang \(retained.map(String.init).joined(separator: ", "))."
                Text(summary)
                    .font(.caption)
                    .foregroundStyle(.secondary)
                    .lineLimit(2)
                    .help("Các trang cần đối chiếu trong PDF gốc gồm \(pages.map(String.init).joined(separator: ", ")).")
            }
            if isDone, let count = job.unresolvedSegments, count > 0 {
                Text("Có \(count) đoạn được giữ nguyên sau khi thử lại. Xem mục segments trong báo cáo để biết lý do.")
                    .font(.caption)
                    .foregroundStyle(.secondary)
            }

            HStack(spacing: 8) {
                if isDone {
                    if job.isEpub {
                        Button("Mở kết quả") {
                            if let primary = job.primaryFile, FileManager.default.fileExists(atPath: primary) {
                                controller.openDocumentFile(primary)
                            } else {
                                controller.openResults(folderTarget)
                            }
                        }
                        .buttonStyle(.borderedProminent)
                    } else {
                        Button("Mở kết quả") { controller.openPDF(for: job) }
                            .buttonStyle(.borderedProminent)
                        if job.mode == .both {
                            Button("Mở song ngữ") { controller.openPDF(for: job, dual: true) }
                        }
                    }
                } else if !isRunning {
                    let canResume = isPausedOrPartial || job.phase == .failed || job.phase == .cancelled
                    Button(canResume ? "Tiếp tục" : "Bắt đầu") { controller.startJob(job.id) }
                        .buttonStyle(.borderedProminent)
                        .disabled(controller.running)
                }

                if job.isEpub, !isDone, let primary = job.primaryFile,
                   FileManager.default.fileExists(atPath: primary) {
                    Button("Mở bản đang dịch") { controller.openDocumentFile(primary) }
                }
                if !isRunning && (!job.isEpub || !isDone) {
                    Button("Cấu hình") { controller.openOptions(for: job) }
                        .disabled(controller.running)
                }
                if let dir = folderTarget, FileManager.default.fileExists(atPath: dir) {
                    if let report = job.qualityReport, FileManager.default.fileExists(atPath: report.path) {
                        Button {
                            NSWorkspace.shared.activateFileViewerSelecting([report])
                        } label: {
                            Image(systemName: "doc.text.magnifyingglass")
                        }
                        .help("Hiện báo cáo kiểm tra PDF trong Finder")
                        .accessibilityLabel("Hiện báo cáo kiểm tra PDF")
                    }
                    Button {
                        controller.openResults(dir)
                    } label: {
                        Image(systemName: "folder")
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.small)
                    .help("Mở thư mục sách và các chương lẻ")
                }
                if job.id != controller.current {
                    Button { controller.remove(job.id) } label: {
                        Image(systemName: "xmark")
                            .font(.caption.weight(.semibold))
                            .foregroundStyle(.secondary)
                    }
                    .buttonStyle(.plain)
                    .padding(.leading, 2)
                    .help("Bỏ khỏi danh sách").accessibilityLabel("Bỏ khỏi hàng đợi")
                }
            }
            .controlSize(.small)
            .contextMenu {
                if isPausedOrPartial {
                    Button("Hủy tác vụ", role: .destructive) { panelOptions.confirmCancelJob = job }
                        .disabled(controller.running)
                }
            }

            if !isDone {
                if let frac = job.progressFraction, frac > 0 {
                    ProgressView(value: min(1.0, max(0.0, frac)), total: 1.0)
                } else if job.chaptersTotal > 0 && job.chaptersDone > 0 {
                    ProgressView(value: Double(job.chaptersDone), total: Double(job.chaptersTotal))
                } else if job.total > 0 && job.done > 0 {
                    ProgressView(value: Double(job.done), total: Double(job.total))
                }
            }

            let progressDetail: String = {
                if isDone {
                    if job.chaptersTotal > 0 {
                        return job.kind == .preview
                            ? (job.isEpub ? "1 chương đầu" : "\(job.total) trang đầu")
                            : "\(job.chaptersTotal) chương"
                    }
                    return job.total > 0 ? "\(job.total) trang" : ""
                }
                if job.isEpub, let sDone = job.segmentDone, let sTot = job.segmentTotal, sTot > 0 {
                    let pct = (job.progressFraction ?? (Double(sDone) / Double(sTot))) * 100.0
                    return String(format: "%d/%d đoạn (%.1f%%)", sDone, sTot, pct)
                }
                if job.chaptersTotal > 0 {
                    return !job.isEpub && job.total > 0
                        ? "\(job.done)/\(job.total) trang"
                        : "\(job.chaptersDone)/\(job.chaptersTotal) chương"
                }
                return "Chờ dịch"
            }()
            let modeLabel = job.isEpub
                ? (job.mode?.epubLabel ?? (controller.settings.epubMode ?? .dual).outputMode.epubLabel)
                : (job.mode?.label ?? controller.settings.mode.label)
            let format = job.isEpub ? job.formatLabel : "PDF \((job.mode == nil ? controller.settings.pdfEngine ?? .fast : job.pdfEngine).shortLabel)"
            let metaItems = [format, modeLabel, progressDetail, job.displayAuthorMeta ?? ""]
                .filter { !$0.isEmpty }
            Text(metaItems.joined(separator: "   ·   "))
                .font(.callout)
                .foregroundStyle(.secondary)
                .lineLimit(1)

            if !job.chapters.isEmpty {
                DisclosureGroup(
                    isExpanded: Binding(
                        get: { controller.expandedJobs.contains(job.id) },
                        set: { open in
                            if open { controller.expandedJobs.insert(job.id) }
                            else { controller.expandedJobs.remove(job.id) }
                        }
                    )
                ) {
                    VStack(alignment: .leading, spacing: 4) {
                        ForEach(job.chapters) { chapter in
                            chapterRow(chapter, job: job)
                        }
                    }
                    .padding(.top, 4)
                } label: {
                    Text("Chi tiết chương (\(job.chaptersDone)/\(job.chaptersTotal))")
                        .font(.caption.weight(.medium))
                        .foregroundStyle(.secondary)
                }
            }
        }
        .padding(.vertical, 3)
    }

    @ViewBuilder
    func chapterRow(_ chapter: ChapterProgress, job: PDFJob) -> some View {
        HStack(spacing: 8) {
            chapterIcon(chapter.status)
            Text("\(chapter.index). \(chapter.title)")
                .font(.callout)
                .lineLimit(1)
            if !job.isEpub {
                Text("tr. \(chapter.startPage)–\(chapter.endPage)")
                    .font(.caption)
                    .foregroundStyle(.tertiary)
            }
            Spacer()
            if chapter.status == "done", let dur = chapter.durationSeconds, dur > 0 {
                Text(String(format: "%.1fs", dur))
                    .font(.caption)
                    .foregroundStyle(.secondary)
            } else if chapter.status != "done" {
                Text(chapter.statusLabel)
                    .font(.caption)
                    .foregroundStyle(chapter.status == "failed" ? .red : .secondary)
            }
            if chapter.status == "failed", let reason = chapter.error {
                Text(reason).font(.caption2).foregroundStyle(.red).lineLimit(2).help(reason)
            }
            if chapter.status == "pending" || chapter.status == "running" {
                Button(chapter.status == "running" ? "Hủy phần này" : "Bỏ qua") {
                    controller.skipChapter(jobId: job.id, chapter: chapter)
                }
                .controlSize(.mini)
                .help("Bỏ qua phần này và chuyển sang phần tiếp theo")
            } else if chapter.status == "skipped" || chapter.status == "failed" {
                Button("Dịch lại phần này") {
                    controller.retryChapter(jobId: job.id, chapter: chapter)
                }
                .disabled(controller.running)
                .controlSize(.mini)
            }
            if chapter.status == "done", !job.isEpub {
                Button("Đọc chương") { controller.openPDF(for: job, chapter: chapter) }
                    .buttonStyle(.bordered)
                    .controlSize(.mini)
            } else if chapter.status == "done", let file = chapter.file, FileManager.default.fileExists(atPath: file) {
                Button("Đọc chương") {
                    controller.openDocumentFile(file)
                }
                .buttonStyle(.bordered)
                .controlSize(.mini)
            }
        }
        .padding(.vertical, 3)
        .padding(.horizontal, 8)
        .background(Color.secondary.opacity(0.04), in: RoundedRectangle(cornerRadius: 6))
    }

    @ViewBuilder
    func chapterIcon(_ status: String) -> some View {
        switch status {
        case "done":
            Image(systemName: "checkmark.circle.fill").foregroundStyle(.green)
        case "running":
            Image(systemName: "arrow.triangle.2.circlepath.circle.fill").foregroundStyle(Color.accentColor)
        case "skipped":
            Image(systemName: "forward.end.circle.fill").foregroundStyle(.orange)
        case "failed":
            Image(systemName: "exclamationmark.triangle.fill").foregroundStyle(.red)
        default:
            Image(systemName: "clock").foregroundStyle(.secondary)
        }
    }

    func drop(_ providers: [NSItemProvider]) -> Bool {
        let items = providers.filter { $0.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) }
        guard !items.isEmpty else { return false }
        let group = DispatchGroup()
        let urls = DroppedFiles()
        for (index, item) in items.enumerated() {
            group.enter()
            _ = item.loadDataRepresentation(forTypeIdentifier: UTType.fileURL.identifier) { data, _ in
                if let data, let url = URL(dataRepresentation: data, relativeTo: nil) {
                    urls.add(url, at: index)
                    group.leave()
                    return
                }
                _ = item.loadObject(ofClass: URL.self) { url, _ in
                    if let url { urls.add(url, at: index) }
                    group.leave()
                }
            }
        }
        group.notify(queue: .main) {
            controller.add(urls.ordered(), presentOptionsIfSingle: true)
        }
        return true
    }
}

@MainActor
private final class JobOptionsDraft: ObservableObject {
    @Published var langIn: SourceLanguage = .en
    @Published var langOut: TargetLanguage = .vi
    @Published var outputMode: OutputMode = .mono
    @Published var pdfEngine: PDFEngine = .fast
    @Published var scopeAll = true
    @Published var fromPageText = "1"
    @Published var toPageText = ""
    @Published var pageRangeText = ""
    @Published var chapterRangeText = ""
    @Published var selectedChapterIDs: Set<Int> = []
    @Published var validationError = ""
}

private extension View {
    @ViewBuilder
    func onValueChange<Value: Equatable>(of value: Value, perform action: @escaping (Value) -> Void) -> some View {
        if #available(macOS 14.0, *) {
            onChange(of: value) { _, newValue in action(newValue) }
        } else {
            onChange(of: value, perform: action)
        }
    }
}

struct JobOptionsSheet: View {
    @ObservedObject var controller: Controller
    let job: PDFJob
    let isNew: Bool

    @StateObject private var draft = JobOptionsDraft()

    private var maxSourcePages: Int? {
        if let info = controller.inspectedDoc, info.path == job.path, info.pages > 0 {
            return info.pages
        }
        return job.totalSourcePages
    }

    private var chapterChoices: [ChapterProgress] {
        if let info = controller.inspectedDoc, info.path == job.path, !info.chapters.isEmpty {
            return info.chapters
        }
        return job.chapters
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack(spacing: 8) {
                Text(job.formatLabel)
                    .font(.caption.weight(.bold))
                    .foregroundStyle(job.isEpub ? Color.teal : Color.orange)
                    .padding(.horizontal, 7)
                    .padding(.vertical, 3)
                    .background((job.isEpub ? Color.teal : Color.orange).opacity(0.15), in: RoundedRectangle(cornerRadius: 5))
                VStack(alignment: .leading, spacing: 2) {
                    Text("Tùy chọn dịch · \(job.displayTitle)")
                        .font(.title3.bold())
                        .lineLimit(1)
                    if controller.inspectingDoc && maxSourcePages == nil {
                        Text("Đang đọc cấu trúc tài liệu…").font(.caption).foregroundStyle(.secondary)
                    } else if let maxP = maxSourcePages {
                        Text(job.isEpub ? "Tổng: \(maxP) chương" : "Tổng: \(maxP) trang")
                            .font(.caption).foregroundStyle(.secondary)
                    }
                }
                Spacer()
            }

            Divider()

            HStack(spacing: 16) {
                VStack(alignment: .leading, spacing: 4) {
                    Text("Ngôn ngữ nguồn").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    Picker("Ngôn ngữ nguồn", selection: $draft.langIn) {
                        ForEach(SourceLanguage.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden()
                }
                VStack(alignment: .leading, spacing: 4) {
                    Text("Ngôn ngữ đích").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                    Picker("Ngôn ngữ đích", selection: $draft.langOut) {
                        ForEach(TargetLanguage.allCases) { Text($0.label).tag($0) }
                    }
                    .labelsHidden()
                }
            }

            VStack(alignment: .leading, spacing: 6) {
                Text("Chế độ xuất").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
                Picker("Chế độ xuất", selection: $draft.outputMode) {
                    ForEach(OutputMode.allCases) { Text($0.printOptionLabel).tag($0) }
                }
                .pickerStyle(.radioGroup)
                .labelsHidden()
            }

            Divider()

            if !job.isEpub {
                Picker("Chế độ dịch PDF", selection: $draft.pdfEngine) {
                    ForEach(PDFEngine.allCases) { Text($0.label).tag($0) }
                }
                .disabled(!job.canChangePDFEngine)
                pdfScopeSection
            } else {
                epubScopeSection
            }

            if !draft.validationError.isEmpty {
                Text(draft.validationError)
                    .font(.caption)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }

            Divider()

            HStack {
                Spacer()
                Button("Hủy") {
                    controller.dismissOptions(cancelNew: isNew)
                }
                .keyboardShortcut(.cancelAction)
                Button(isNew ? "Thêm vào hàng đợi" : "Lưu tùy chọn") {
                    submit(startImmediately: false)
                }
                Button("Bắt đầu dịch") {
                    submit(startImmediately: true)
                }
                .buttonStyle(.borderedProminent)
                .keyboardShortcut(.defaultAction)
                .disabled(controller.running)
            }
        }
        .padding(20)
        .frame(width: 580)
        .onAppear(perform: loadInitialValues)
        .onValueChange(of: controller.inspectedDoc) { info in
            guard let info, info.path == job.path else { return }
            if !job.isEpub {
                if draft.toPageText.isEmpty && info.pages > 0 {
                    draft.toPageText = String(info.pages)
                }
            } else if draft.selectedChapterIDs.isEmpty && !info.chapters.isEmpty {
                draft.selectedChapterIDs = Set(info.chapters.map(\.index))
                draft.chapterRangeText = Controller.formatChapterIndices(draft.selectedChapterIDs)
            }
        }
    }

    private var pdfScopeSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Phạm vi trang (PDF)").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            Picker("Phạm vi trang", selection: $draft.scopeAll) {
                Text(maxSourcePages.map { "Tất cả các trang (1–\($0))" } ?? "Tất cả các trang").tag(true)
                Text("Chọn trang cụ thể").tag(false)
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()

            if !draft.scopeAll {
                VStack(alignment: .leading, spacing: 8) {
                    HStack(spacing: 8) {
                        Text("Từ trang")
                        TextField("1", text: Binding(
                            get: { draft.fromPageText },
                            set: { newVal in
                                draft.fromPageText = newVal
                                syncSimplePagePair()
                            }
                        ))
                        .frame(width: 72)
                        Text("đến trang")
                        TextField(maxSourcePages.map(String.init) ?? "5", text: Binding(
                            get: { draft.toPageText },
                            set: { newVal in
                                draft.toPageText = newVal
                                syncSimplePagePair()
                            }
                        ))
                        .frame(width: 72)
                        Spacer()
                    }
                    HStack(spacing: 8) {
                        Text("Hoặc dải trang")
                        TextField("Ví dụ: 1-50, 120-150", text: $draft.pageRangeText)
                            .onValueChange(of: draft.pageRangeText) { _ in draft.validationError = "" }
                    }
                }
                .textFieldStyle(.roundedBorder)
                .padding(.leading, 18)
            }
        }
    }

    private var epubScopeSection: some View {
        VStack(alignment: .leading, spacing: 8) {
            Text("Phạm vi chương (EPUB)").font(.caption.weight(.semibold)).foregroundStyle(.secondary)
            Picker("Phạm vi chương", selection: $draft.scopeAll) {
                Text(chapterChoices.isEmpty ? "Tất cả các chương" : "Tất cả \(chapterChoices.count) chương").tag(true)
                Text("Chọn từng chương / dải chương").tag(false)
            }
            .pickerStyle(.radioGroup)
            .labelsHidden()

            if !draft.scopeAll {
                VStack(alignment: .leading, spacing: 6) {
                    HStack(spacing: 8) {
                        Text("Dải chương:")
                        TextField("Ví dụ: 1-3, 5", text: Binding(
                            get: { draft.chapterRangeText },
                            set: { newVal in
                                draft.chapterRangeText = newVal
                                let maxC = max(1, chapterChoices.count)
                                if let parsed = Controller.parseChapterRange(newVal, maxChapter: maxC) {
                                    draft.selectedChapterIDs = parsed
                                    draft.validationError = ""
                                }
                            }
                        ))
                        .textFieldStyle(.roundedBorder)
                        Button("Chọn hết") {
                            draft.selectedChapterIDs = Set(chapterChoices.map(\.index))
                            draft.chapterRangeText = Controller.formatChapterIndices(draft.selectedChapterIDs)
                            draft.validationError = ""
                        }
                        .controlSize(.small)
                        Button("Bỏ chọn") {
                            draft.selectedChapterIDs.removeAll()
                            draft.chapterRangeText = ""
                        }
                        .controlSize(.small)
                    }
                    if !chapterChoices.isEmpty {
                        ScrollView {
                            VStack(alignment: .leading, spacing: 4) {
                                ForEach(chapterChoices) { ch in
                                    Toggle(isOn: Binding(
                                        get: { draft.selectedChapterIDs.contains(ch.index) },
                                        set: { isOn in
                                            if isOn { draft.selectedChapterIDs.insert(ch.index) }
                                            else { draft.selectedChapterIDs.remove(ch.index) }
                                            draft.chapterRangeText = Controller.formatChapterIndices(draft.selectedChapterIDs)
                                            draft.validationError = ""
                                        }
                                    )) {
                                        Text("\(ch.index). \(ch.title)").font(.callout).lineLimit(1)
                                    }
                                    .toggleStyle(.checkbox)
                                }
                            }
                        }
                        .frame(maxHeight: 150)
                        .padding(8)
                        .background(Color.secondary.opacity(0.06), in: RoundedRectangle(cornerRadius: 8))
                    }
                }
                .padding(.leading, 18)
            }
        }
    }

    private func loadInitialValues() {
        draft.langIn = SourceLanguage(rawValue: job.langIn ?? "en") ?? .en
        draft.langOut = TargetLanguage(rawValue: job.langOut ?? "vi") ?? .vi
        draft.outputMode = job.mode ?? (job.isEpub ? (controller.settings.epubMode ?? .dual).outputMode : controller.settings.mode)
        draft.pdfEngine = job.pdfEngine
        if !job.isEpub {
            if let spec = job.pageRangeSpec, !spec.isEmpty {
                draft.scopeAll = false
                draft.pageRangeText = spec
                let parts = spec.split(separator: "-")
                if parts.count == 2 {
                    draft.fromPageText = parts[0].trimmingCharacters(in: .whitespaces)
                    draft.toPageText = parts[1].trimmingCharacters(in: .whitespaces)
                }
            } else {
                draft.scopeAll = true
                draft.fromPageText = "1"
                draft.toPageText = maxSourcePages.map(String.init) ?? ""
                draft.pageRangeText = ""
            }
        } else {
            if let sel = job.selectedChapterIndices, !sel.isEmpty {
                draft.scopeAll = false
                draft.selectedChapterIDs = Set(sel)
                draft.chapterRangeText = Controller.formatChapterIndices(draft.selectedChapterIDs)
            } else {
                draft.scopeAll = true
                draft.selectedChapterIDs = Set(chapterChoices.map(\.index))
                draft.chapterRangeText = Controller.formatChapterIndices(draft.selectedChapterIDs)
            }
        }
    }

    private func syncSimplePagePair() {
        let a = draft.fromPageText.trimmingCharacters(in: .whitespacesAndNewlines)
        let b = draft.toPageText.trimmingCharacters(in: .whitespacesAndNewlines)
        if !a.isEmpty && !b.isEmpty {
            draft.pageRangeText = "\(a)-\(b)"
        } else if !a.isEmpty {
            draft.pageRangeText = a
        }
        draft.validationError = ""
    }

    private func submit(startImmediately: Bool) {
        draft.validationError = ""
        var finalPageRange: String? = nil
        var finalChapters: [Int]? = nil
        if !draft.scopeAll {
            if !job.isEpub {
                let rawSpec = draft.pageRangeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    ? "\(draft.fromPageText.trimmingCharacters(in: .whitespaces))-\(draft.toPageText.trimmingCharacters(in: .whitespaces))"
                    : draft.pageRangeText
                let res = Controller.validatePageRanges(rawSpec, maxPage: maxSourcePages)
                if let err = res.error {
                    draft.validationError = err
                    return
                }
                finalPageRange = res.normalized
            } else {
                if !draft.chapterRangeText.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty && !chapterChoices.isEmpty {
                    guard let parsed = Controller.parseChapterRange(draft.chapterRangeText, maxChapter: chapterChoices.count), !parsed.isEmpty else {
                        draft.validationError = "Dải chương vượt quá phạm vi 1–\(chapterChoices.count) hoặc chưa chọn chương nào."
                        return
                    }
                    draft.selectedChapterIDs = parsed
                }
                if draft.selectedChapterIDs.isEmpty {
                    draft.validationError = "Vui lòng chọn ít nhất 1 chương để dịch."
                    return
                }
                if chapterChoices.isEmpty || draft.selectedChapterIDs.count < chapterChoices.count {
                    finalChapters = draft.selectedChapterIDs.sorted()
                }
            }
        }
        controller.applyOptions(
            to: job.id,
            langIn: draft.langIn.rawValue,
            langOut: draft.langOut.rawValue,
            mode: draft.outputMode,
            pdfEngine: draft.pdfEngine,
            pageRangeSpec: finalPageRange,
            selectedChapterIndices: finalChapters,
            totalSourcePages: maxSourcePages,
            startImmediately: startImmediately
        )
    }
}

private final class DroppedFiles: @unchecked Sendable {
    private let lock = NSLock()
    private var urls: [Int: URL] = [:]

    func add(_ url: URL, at index: Int) {
        lock.lock()
        defer { lock.unlock() }
        urls[index] = url
    }

    func ordered() -> [URL] {
        lock.lock()
        defer { lock.unlock() }
        return urls.keys.sorted().compactMap { urls[$0] }
    }
}

@MainActor
final class SettingsEditor: ObservableObject {
    @Published var draft = Settings()
    @Published var selected: String?
    @Published var keys: [String: String] = [:]
    @Published var deletedKeys: Set<String> = []
    @Published var failure = ""
    @Published var advanced = false
}

struct SettingsView: View {
    @ObservedObject var controller: Controller
    @StateObject private var editor = SettingsEditor()
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        let currentRoute = editor.draft.route ?? .cloud
        return VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 10) {
                Text("Chế độ sử dụng:")
                    .font(.subheadline.weight(.semibold))
                HStack(spacing: 3) {
                    settingsModeButton(
                        title: "API Đám mây",
                        icon: "cloud.fill",
                        selected: currentRoute == .cloud
                    ) {
                        editor.draft.route = .cloud
                        controller.settingsTab = .api
                        editor.failure = ""
                    }
                    settingsModeButton(
                        title: "Dịch trên Mac (Ollama)",
                        icon: "desktopcomputer",
                        selected: currentRoute == .ollama
                    ) {
                        editor.draft.route = .ollama
                        controller.settingsTab = .local
                        editor.failure = ""
                        controller.manage("ollama-status", silent: true)
                    }
                }
                .padding(3)
                .background(Color.secondary.opacity(0.14), in: RoundedRectangle(cornerRadius: 8))
                Spacer()
            }

            TabView(selection: Binding(
                get: { controller.settingsTab },
                set: { newTab in
                    controller.settingsTab = newTab
                    editor.failure = ""
                    if !controller.managementBusy {
                        controller.managementMessage = ""
                        if newTab == .local { controller.manage("ollama-status", silent: true) }
                    }
                }
            )) {
                apiSettings.tabItem { Text("API Đám mây") }.tag(SettingsTab.api)
                localSettings.tabItem { Text("Dịch trên Mac (Ollama)") }.tag(SettingsTab.local)
            }
            .frame(minHeight: 450)
            if let fraction = controller.managementFraction {
                ProgressView(value: fraction)
            }
            if !controller.managementMessage.isEmpty {
                Text(controller.managementMessage).font(.callout).foregroundStyle(.secondary)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if !editor.failure.isEmpty {
                Text(editor.failure)
                    .font(.callout)
                    .foregroundStyle(.red)
                    .fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                Spacer()
                Button("Hủy") { dismiss() }.keyboardShortcut(.cancelAction)
                if controller.settingsTab == .api && currentRoute != .cloud {
                    Button("Lưu & Chuyển sang API") {
                        editor.draft.route = .cloud
                        commitSave()
                    }
                } else if controller.settingsTab == .local && currentRoute != .ollama {
                    Button("Lưu & Chuyển sang Ollama") {
                        editor.draft.route = .ollama
                        commitSave()
                    }
                }
                Button("Lưu cài đặt") {
                    commitSave()
                }.keyboardShortcut(.defaultAction)
                .buttonStyle(.borderedProminent)
            }
        }
        .padding(20)
        .frame(width: 760)
        .onAppear {
            editor.draft = controller.settings
            if editor.draft.route == nil { editor.draft.route = .cloud }
            editor.selected = editor.draft.providers.first(where: { !$0.isFreePreset && $0.enabled })?.id
                ?? editor.draft.providers.first?.id
            editor.keys = [:]
            editor.deletedKeys = []
            editor.failure = ""
            controller.managementMessage = ""
            if controller.settingsTab == .local { controller.manage("ollama-status", silent: true) }
        }
    }

    @ViewBuilder
    private func settingsModeButton(title: String, icon: String, selected: Bool, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            HStack(spacing: 5) {
                Image(systemName: icon).font(.caption.weight(.semibold))
                Text(title).font(.callout.weight(selected ? .semibold : .regular))
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 5)
            .foregroundStyle(selected ? Color.white : Color.primary)
            .background(selected ? Color.accentColor : Color.clear, in: RoundedRectangle(cornerRadius: 6))
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }

    private func hasStoredOrDraftKey(for id: String) -> Bool {
        let typed = editor.keys[id, default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
        if !typed.isEmpty { return true }
        if editor.deletedKeys.contains(id) { return false }
        return controller.keyExists(id)
    }

    private func isValidProviderURL(_ raw: String) -> Bool {
        let trimmed = raw.trimmingCharacters(in: .whitespacesAndNewlines)
        guard let comps = URLComponents(string: trimmed),
              let scheme = comps.scheme?.lowercased(),
              let host = comps.host?.lowercased(), !host.isEmpty else {
            return false
        }
        if comps.user != nil || comps.password != nil || comps.query != nil || comps.fragment != nil {
            return false
        }
        if scheme == "https" { return true }
        if scheme == "http" && (host == "127.0.0.1" || host == "localhost" || host == "::1") {
            return true
        }
        return false
    }

    private func commitSave() {
        editor.failure = ""
        for idx in editor.draft.providers.indices {
            editor.draft.providers[idx].url = editor.draft.providers[idx].url.trimmingCharacters(in: .whitespacesAndNewlines)
            editor.draft.providers[idx].model = editor.draft.providers[idx].model.trimmingCharacters(in: .whitespacesAndNewlines)
            let p = editor.draft.providers[idx]
            guard p.enabled && !p.isFreePreset else { continue }
            if !isValidProviderURL(p.url) {
                editor.selected = p.id
                controller.settingsTab = .api
                editor.failure = "Nguồn '\(p.name)' đang bật nhưng URL API chưa hợp lệ (cần https://... hoặc http://127.0.0.1... và không chứa ?query)."
                return
            }
            if p.model.isEmpty {
                editor.selected = p.id
                controller.settingsTab = .api
                editor.failure = "Nguồn '\(p.name)' đang bật nhưng chưa nhập tên Model."
                return
            }
            if !hasStoredOrDraftKey(for: p.id) {
                editor.selected = p.id
                controller.settingsTab = .api
                editor.failure = "Nguồn '\(p.name)' đang bật nhưng chưa nhập Khóa API."
                return
            }
            if p.cost == .unconfirmed {
                editor.selected = p.id
                controller.settingsTab = .api
                editor.failure = "Nguồn '\(p.name)' đang bật: vui lòng chọn mục Chi phí (Free Tier hoặc Cho phép tính phí)."
                return
            }
        }
        do {
            for deletedId in editor.deletedKeys {
                let typed = editor.keys[deletedId, default: ""].trimmingCharacters(in: .whitespacesAndNewlines)
                if typed.isEmpty {
                    controller.removeKey(deletedId)
                }
            }
            try controller.saveSettings(editor.draft, keys: editor.keys)
            if !controller.running {
                controller.message = "Đã lưu cài đặt nguồn dịch · Chế độ hiện tại: \(controller.currentRouteSummary)."
            }
            if (controller.settings.route ?? .cloud) == .ollama && !controller.running {
                controller.manage("ollama-status", silent: true)
            }
            dismiss()
        } catch {
            editor.failure = "Không lưu được cài đặt hoặc khóa: \(error.localizedDescription)"
        }
    }

    var apiSettings: some View {
        VStack(alignment: .leading, spacing: 12) {
            Toggle("Chỉ dùng nguồn miễn phí", isOn: $editor.draft.freeOnly)
            Text("Áp dụng chung cho cả PDF và EPUB. Mặc định dùng SiliconFlow Free (pool_max_workers = 4, miễn phí không cần khóa). Nguồn trả phí chỉ đủ điều kiện khi bạn chọn Cho phép tính phí và tắt bộ lọc miễn phí.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Divider()
            HStack(alignment: .top, spacing: 16) {
                VStack(spacing: 8) {
                    List(selection: $editor.selected) {
                        ForEach(editor.draft.providers) { provider in
                            HStack(spacing: 6) {
                                Image(systemName: provider.enabled ? "checkmark.circle.fill" : "circle")
                                    .foregroundStyle(provider.enabled ? Color.accentColor : .secondary)
                                Text(provider.name).lineLimit(1)
                                Spacer(minLength: 2)
                                if !provider.isFreePreset && hasStoredOrDraftKey(for: provider.id) {
                                    Image(systemName: "key.fill")
                                        .font(.caption2)
                                        .foregroundStyle(.secondary)
                                        .help("Đã có khóa API")
                                }
                            }.tag(provider.id)
                        }
                    }.listStyle(.inset).frame(minHeight: 210)
                    HStack {
                        Button { move(-1) } label: { Image(systemName: "arrow.up") }
                            .help("Tăng ưu tiên").accessibilityLabel("Tăng ưu tiên")
                        Button { move(1) } label: { Image(systemName: "arrow.down") }
                            .help("Giảm ưu tiên").accessibilityLabel("Giảm ưu tiên")
                        Spacer()
                        Button("Thêm endpoint") {
                            var item = Provider.custom
                            item.id = "custom-" + UUID().uuidString.lowercased()
                            item.cost = .paid
                            editor.draft.providers.append(item)
                            editor.selected = item.id
                        }
                    }
                }.frame(width: 245)
                if let index = editor.draft.providers.firstIndex(where: { $0.id == editor.selected }) {
                    fields($editor.draft.providers[index])
                }
            }
            DisclosureGroup("Nâng cao", isExpanded: $editor.advanced) {
                VStack(alignment: .leading) {
                    Stepper("Cụm trang khi PDF không có mục lục   \(editor.draft.batchPages) / 50",
                            value: $editor.draft.batchPages, in: 1...50)
                    Stepper("Worker API đám mây mở rộng   \(editor.draft.workers)",
                            value: $editor.draft.workers, in: 1...4)
                    Stepper("Số lần chuyển API dự phòng mỗi sách   \(editor.draft.maxSwitches)",
                            value: $editor.draft.maxSwitches, in: 0...10)
                    Toggle("Cho phép chuyển sang nguồn dự phòng trả phí", isOn: Binding(
                        get: { editor.draft.allowPaidFallback ?? false },
                        set: { editor.draft.allowPaidFallback = $0 }
                    ))
                    .disabled(editor.draft.freeOnly)
                    Toggle("Chế độ treo máy (tự thử lại khi API gián đoạn)", isOn: Binding(
                        get: { editor.draft.unattendedMode ?? false },
                        set: { editor.draft.unattendedMode = $0 }
                    ))
                    Text("Khi hết API dự phòng, tự nghỉ 30–180 giây (tối đa 60 phút) và giữ Mac không ngủ nếu lỗi mạng/rate limit tạm thời. Dừng ngay nếu sai khóa hoặc hết số dư.")
                        .font(.caption)
                        .foregroundStyle(.secondary)
                        .fixedSize(horizontal: false, vertical: true)
                }.padding(.top, 7)
            }
        }
        .padding(14)
    }

    var localSettings: some View {
        let workersBinding = Binding<Int>(
            get: { min(2, max(1, editor.draft.ollamaWorkers ?? 1)) },
            set: { editor.draft.ollamaWorkers = min(2, max(1, $0)) }
        )
        return VStack(alignment: .leading, spacing: 12) {
            Text("Dịch trên Mac (Ollama)").font(.title2.bold())
            Text("Endpoint: http://127.0.0.1:11434/v1 · 100% offline cho cả PDF & EPUB · Kèm glossary.csv")
                .foregroundStyle(.secondary)
            Label(controller.ollamaInstalled ? "Đã cài đặt Ollama" : "Chưa cài đặt Ollama",
                  systemImage: controller.ollamaInstalled ? "checkmark.circle.fill" : "circle")
            Label(controller.ollamaStatusSummary,
                  systemImage: controller.localConnected ? "bolt.horizontal.circle.fill" : "pause.circle")
            HStack {
                if !controller.localConnected {
                    Button(controller.ollamaInstalled ? "Bật dịch vụ Ollama" : "Tải Ollama",
                           action: controller.startOrOpenOllama)
                        .disabled(controller.managementBusy)
                }
                Button("Làm mới trạng thái") { controller.manage("ollama-status") }
                    .disabled(controller.managementBusy)
                Button("Giải phóng RAM ngay (ollama stop)") {
                    let model = (editor.draft.ollamaModel ?? .medium).rawValue
                    controller.manage("ollama-stop", value: model)
                }
                .disabled(!controller.localConnected || controller.managementBusy)
            }
            Divider()
            Picker("Model chuyên dịch", selection: Binding(get: { editor.draft.ollamaModel ?? .medium },
                                                           set: { editor.draft.ollamaModel = $0 })) {
                ForEach(LocalModel.allowed) { model in
                    Text(model.label + (controller.localModels.contains(model.rawValue) ? " · Đã tải" : " · Chưa tải"))
                        .tag(model)
                }
            }
            Stepper("Số luồng đồng thời (pool_max_workers): \(workersBinding.wrappedValue) (tối ưu MacBook Air 16 GB: khuyến nghị 1, tối đa 2)",
                    value: workersBinding, in: 1...2)
            let model = editor.draft.ollamaModel ?? .medium
            let downloaded = controller.localModels.contains(model.rawValue)
            Text(controller.localVerified.contains(model.rawValue) ? "Trạng thái: Đã kiểm chứng luồng dịch offline Anh → Việt" :
                 (downloaded ? "Đã tải model. Bấm Kiểm tra PDF offline để xác nhận." : "Chưa tải model này."))
                .foregroundStyle(.secondary)
            HStack {
                Button("Tải model · \(model.size)") { controller.manage("ollama-pull", value: model.rawValue) }
                    .disabled(!controller.localConnected || downloaded || controller.managementBusy)
                Button("Kiểm tra PDF offline") { controller.manage("ollama-check", value: model.rawValue) }
                    .disabled(!controller.localConnected || !downloaded || controller.managementBusy)
                Button("Chuẩn bị tài nguyên PDF") { controller.manage("prepare-assets") }
                    .disabled(controller.managementBusy)
            }
            Text("Ollama tự giải phóng model theo thời gian giữ model của dịch vụ. Dùng nút Giải phóng RAM khi bạn muốn dỡ model đang chọn.")
                .foregroundStyle(.secondary)
            Toggle("Chọn Dịch trên Mac (Ollama) làm chế độ hiện tại", isOn: Binding(
                get: { editor.draft.route == .ollama },
                set: { editor.draft.route = $0 ? .ollama : .cloud }
            ))
            Spacer(minLength: 3)
        }
        .padding(14)
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    func fields(_ provider: Binding<Provider>) -> some View {
        let id = provider.wrappedValue.id
        let preset = provider.wrappedValue.isFreePreset
        let verified = controller.sourceChecks.contains(id)
        let hasSavedKey = controller.keyExists(id) && !editor.deletedKeys.contains(id)
        return VStack(alignment: .leading, spacing: 9) {
            Toggle("Bật nhà cung cấp", isOn: Binding(
                get: { provider.wrappedValue.enabled },
                set: { isOn in
                    provider.wrappedValue.enabled = isOn
                    editor.failure = ""
                }
            ))
            .disabled(preset && !verified && !provider.wrappedValue.enabled)
            if preset {
                Text(provider.wrappedValue.name).font(.headline)
                Text("Engine tích hợp · pool_max_workers = 4 · miễn phí không cần khóa")
                    .foregroundStyle(.secondary)
                Text(verified ? "Đã kiểm chứng Anh → Việt" : "Chưa kiểm chứng")
                    .foregroundStyle(.secondary).accessibilityIdentifier("preset-status")
                Button("Kiểm tra") { controller.manage("check-preset", value: id) }
                    .disabled(controller.managementBusy)
            } else {
                TextField("Tên hiển thị", text: provider.name)
                TextField("URL API (ví dụ: https://api.deepseek.com/v1)", text: provider.url)
                TextField("Model", text: provider.model)
                SecureField("Khóa API mới", text: Binding(
                    get: { editor.keys[id, default: ""] },
                    set: { newKey in
                        editor.keys[id] = newKey
                        let trimmed = newKey.trimmingCharacters(in: .whitespacesAndNewlines)
                        if !trimmed.isEmpty {
                            editor.deletedKeys.remove(id)
                            provider.wrappedValue.enabled = true
                        }
                        editor.failure = ""
                    }
                ))
                HStack {
                    Text(hasSavedKey
                         ? "Đã lưu khóa riêng trong keys/\(id). Để trống ô trên nếu muốn giữ khóa hiện tại."
                         : "Nhập khóa API để kích hoạt nguồn mở rộng này (tự lưu riêng vào keys/\(id) quyền 0600).")
                        .font(.caption)
                        .foregroundStyle(hasSavedKey ? .green : .secondary)
                    Spacer()
                    if hasSavedKey {
                        Button("Xóa khóa đã lưu") {
                            editor.deletedKeys.insert(id)
                            editor.keys[id] = ""
                            provider.wrappedValue.enabled = false
                        }
                        .controlSize(.mini)
                    }
                }
                Picker("Chi phí", selection: Binding(
                    get: { provider.wrappedValue.cost },
                    set: { newCost in
                        provider.wrappedValue.cost = newCost
                        editor.failure = ""
                    }
                )) {
                    ForEach(Cost.allCases.filter { $0 != .free || id != "gemini-pro" }) { Text($0.label).tag($0) }
                }
            }
            Stepper("QPS   \(provider.wrappedValue.qps)", value: provider.qps, in: 1...(preset ? 4 : 100))
        }
        .textFieldStyle(.roundedBorder)
        .frame(maxWidth: .infinity, alignment: .leading)
        .id(id)
    }

    func move(_ offset: Int) {
        guard let index = editor.draft.providers.firstIndex(where: { $0.id == editor.selected }),
              editor.draft.providers.indices.contains(index + offset) else { return }
        editor.draft.providers.swapAt(index, index + offset)
    }
}

@MainActor
final class AppDelegate: NSObject, NSApplicationDelegate {
    let controller = Controller()

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        guard controller.running else { return .terminateNow }
        controller.pause()
        guard controller.stopping else { return .terminateCancel }
        controller.finishQuit = { sender.reply(toApplicationShouldTerminate: $0) }
        return .terminateLater
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        controller.add(urls)
    }
}

#if !PDF_TRANSLATE_TEST
@main
struct DichTaiLieu: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var delegate

    var body: some Scene {
        Window("Dịch tài liệu", id: "main") {
            MainView(controller: delegate.controller)
        }
        .defaultSize(width: 860, height: 610)
    }
}
#endif
