import AppKit
import UniformTypeIdentifiers

@main
struct DropTest {
    @MainActor static func main() async throws {
        let root = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let supportedIDs = Set(Controller.supportedContentTypes.map(\.identifier))
        precondition(supportedIDs.contains("org.idpf.epub-container"))
        precondition(supportedIDs.contains("com.apple.ibooks.epub"))

        try checkLanguages(root: root.appendingPathComponent("Language QA"))
        try checkEndpoints(root: root.appendingPathComponent("API QA"))
        let onePDF = root.appendingPathComponent("Tập một.pdf")
        let twoEPUB = root.appendingPathComponent("Sách AI.epub")
        let threeEPUB = root.appendingPathComponent("Sách Finder.epub")
        let ignoredTXT = root.appendingPathComponent("Ghi chú.txt")
        let subDir = root.appendingPathComponent("Thư mục con")
        try FileManager.default.createDirectory(at: subDir, withIntermediateDirectories: true)

        let oneItem = NSItemProvider(object: onePDF as NSURL)
        let twoItem = NSItemProvider(object: twoEPUB as NSURL)
        let finderDataItem = NSItemProvider()
        let threeData = threeEPUB.dataRepresentation
        finderDataItem.registerDataRepresentation(forTypeIdentifier: UTType.fileURL.identifier, visibility: .all) { completion in
            completion(threeData, nil)
            return nil
        }
        let txtItem = NSItemProvider(object: ignoredTXT as NSURL)
        let controller = Controller(root: root, autoPollOllama: false)
        let view = MainView(controller: controller)

        precondition(controller.openPanelShouldEnable(onePDF))
        precondition(controller.openPanelShouldEnable(twoEPUB))
        precondition(controller.openPanelShouldEnable(subDir))
        precondition(!controller.openPanelShouldEnable(ignoredTXT))

        precondition(view.drop([oneItem, twoItem, finderDataItem, oneItem, txtItem]), "File URLs should be accepted")
        for _ in 0..<80 where controller.jobs.count < 3 {
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        precondition(controller.jobs.map(\.path) == [onePDF.path, twoEPUB.path, threeEPUB.path])
        precondition(controller.jobs[0].formatLabel == "PDF" && !controller.jobs[0].isEpub)
        precondition(controller.jobs[1].formatLabel == "EPUB" && controller.jobs[1].isEpub)
        precondition(controller.jobs[2].formatLabel == "EPUB" && controller.jobs[2].isEpub)
        precondition(!controller.running)
        precondition(controller.settings.freeOnly && controller.settings.mode == .mono)
        precondition(controller.settings.epubMode == .dual) // Mặc định EPUB là Song ngữ
        precondition(controller.settings.ollamaModel == .medium)
        precondition(controller.settings.ollamaWorkers == 1)
        precondition(controller.settings.autoUnloadOllama == true)

        controller.setMode(.both)
        controller.setEpubMode(.mono)
        controller.setPDFEngine(.deep)
        for _ in 0..<80 where !FileManager.default.fileExists(atPath: root.appendingPathComponent(".app-state/queue.json").path) {
            try await Task.sleep(nanoseconds: 25_000_000)
        }
        let reopened = Controller(root: root, autoPollOllama: false)
        precondition(reopened.settings.mode == .both)
        precondition(reopened.settings.epubMode == .mono)
        precondition(reopened.settings.pdfEngine == .deep)
        precondition(reopened.jobs.map(\.path) == [onePDF.path, twoEPUB.path, threeEPUB.path])
        precondition(!reopened.running)

        var draft = reopened.settings
        precondition(Provider.freePresets.map(\.id) == ["siliconflow-free"])
        precondition(Provider.freePresets[0].enabled == true)
        precondition(!draft.providers.contains(where: { $0.id == "bilibili-free" }))
        precondition(draft.providers.contains(where: { $0.id == "deepinfra" }))
        precondition(draft.providers.contains(where: { $0.id == "deepseek" }))

        let deepinfra = draft.providers.firstIndex { $0.id == "deepinfra" }!
        draft.providers[deepinfra].enabled = true
        draft.providers[deepinfra].cost = .paid
        draft.ollamaWorkers = 5

        var legacy = draft
        legacy.providers.removeAll { $0.isFreePreset }
        legacy.epubMode = nil
        legacy.providers.append(Provider(id: "bilibili-free", name: "Bilibili", url: "https://example.com", model: "x"))
        try reopened.savePrivate(JSONEncoder().encode(legacy),
                                 to: root.appendingPathComponent(".app-state/settings.json"))
        let migrated = Controller(root: root, autoPollOllama: false)
        precondition(!migrated.settings.providers.contains(where: { $0.id == "bilibili-free" }))
        precondition(migrated.settings.providers.first?.id == "siliconflow-free")
        precondition(migrated.settings.ollamaWorkers == 2)
        precondition(migrated.settings.epubMode == .dual)

        let fake = "native-test-secret"
        try reopened.saveSettings(draft, keys: [draft.providers[deepinfra].id: fake])
        precondition(reopened.settings.freeOnly, "Enabling a paid provider must respect freeOnly")
        let key = root.appendingPathComponent("keys/" + draft.providers[deepinfra].id)
        let info = try FileManager.default.attributesOfItem(atPath: key.path)
        precondition(info[.posixPermissions] as? Int == 0o600)
        let settings = try String(contentsOf: root.appendingPathComponent(".app-state/settings.json"), encoding: .utf8)
        precondition(!settings.contains(fake))

        // Kiểm tra chuyển qua lại 2 chế độ API Đám mây <-> Dịch trên Mac (Ollama) và lưu bền vững
        reopened.setRoute(.ollama)
        precondition(reopened.settings.route == .ollama)
        let afterOllama = Controller(root: root, autoPollOllama: false)
        precondition(afterOllama.settings.route == .ollama)
        afterOllama.setRoute(.cloud)
        precondition(afterOllama.settings.route == .cloud)
        let afterCloud = Controller(root: root, autoPollOllama: false)
        precondition(afterCloud.settings.route == .cloud)

        // Kiểm tra queue.json tối giản (thiếu trường done/total/chapters) không làm khóa lưu nguồn/đổi chế độ
        let minimalQueue = #"[{"id":"39571CE5-1E00-455C-88DD-C443C8B9A396","path":"/tmp/sample.epub","mode":"dual"}]"#
        try Data(minimalQueue.utf8).write(to: root.appendingPathComponent(".app-state/queue.json"))
        let fromMinimalQueue = Controller(root: root, autoPollOllama: false)
        precondition(fromMinimalQueue.jobs.count == 1 && fromMinimalQueue.jobs[0].isEpub)
        fromMinimalQueue.setRoute(.ollama)
        precondition(fromMinimalQueue.settings.route == .ollama)

        precondition(fromMinimalQueue.showsOllamaStatus)
        fromMinimalQueue.setRoute(.cloud)
        precondition(!fromMinimalQueue.showsOllamaStatus)
        fromMinimalQueue.localLoaded = ["translategemma:12b"]
        precondition(fromMinimalQueue.showsOllamaStatus)
        fromMinimalQueue.localLoaded = []
        precondition(!fromMinimalQueue.showsOllamaStatus)

        let legacyQueue = #"[{"path":"/tmp/sample.epub","result":"/tmp/result","phase":"needsReview","lastError":"quality-mono.json","langIn":"en","langOut":"vi"}]"#
        try Data(legacyQueue.utf8).write(to: root.appendingPathComponent(".app-state/queue.json"))
        let fromLegacyQueue = Controller(root: root, autoPollOllama: false)
        precondition(fromLegacyQueue.jobs.count == 1)
        let completed = fromLegacyQueue.jobs[0]
        precondition(completed.phase == .completed && completed.lastError == nil && completed.progressFraction == 1)
        precondition(completed.languageBadge == "EN → VI")
        let encoded = try JSONEncoder().encode(completed)
        let serialized = try JSONSerialization.jsonObject(with: encoded) as? [String: Any]
        precondition(serialized?["phase"] as? String == "completed")

        // Kiểm tra tự phục hồi khi queue.json hoặc settings.json bị hỏng cú pháp
        try Data("{corrupt-json".utf8).write(to: root.appendingPathComponent(".app-state/queue.json"))
        let selfHealed = Controller(root: root, autoPollOllama: false)
        precondition(selfHealed.jobs.isEmpty)
        selfHealed.setRoute(.cloud)
        precondition(selfHealed.settings.route == .cloud)
        let reloadedFinal = Controller(root: root, autoPollOllama: false)
        precondition(reloadedFinal.settings.route == .cloud)

        try await checkWorkerLifecycle(root: root)
        try checkModeBoundPDFs(root: root)
        try await checkOptionsAndTwoLevelControls(root: root)
        print("OK: mixed PDF+EPUB drop handler, route switching, partial/corrupt JSON recovery, default EPUB dual mode, Bilibili removal, Ollama 12B defaults, private key storage.")
    }

    @MainActor static func checkEndpoints(root: URL) throws {
        let app = Controller(root: root, autoPollOllama: false)
        let https = "https://api.example.org/v1"
        for base in [https, "http://localhost:11434/v1", "http://[::1]:8080/v1"] {
            precondition(Provider.validURL(base))
        }
        for base in ["http://api.example.org", "https://user@example.org", https + "?secret", https + "#x",
                     "https://example.org:65536", "", "https://example.org/a b"] {
            precondition(!Provider.validURL(base))
        }
        var options = app.settings
        var custom = Provider(id: "custom-01", name: "Example", url: https, model: "test",
                              enabled: true, cost: .free)
        options.providers = [custom]
        try app.saveSettings(options, keys: [custom.id: "fixture"])
        precondition(app.keyExists(custom.id, for: https) && app.activeCloudSummary == "Example")
        precondition(!app.keyExists(custom.id, for: "https://other.example.org/v1"))
        let reopened = Controller(root: root, autoPollOllama: false)
        precondition(reopened.settings.providers.first?.enabled == false)
        for unsafe in ["..", "../settings", "id/name", "", "a\n", String(repeating: "a", count: 81)] {
            custom.id = unsafe
            options.providers = [custom]
            precondition(!app.keyExists(unsafe))
            do {
                try app.saveSettings(options, keys: [unsafe: "fixture"])
                preconditionFailure("invalid provider identifier")
            } catch {}
            do {
                try app.removeKey(unsafe)
                preconditionFailure("invalid key location")
            } catch {}
        }
        try app.removeKey("custom-01")
        precondition(!app.keyExists("custom-01"))
        print("OK: API endpoint validation, key binding, private storage, provider IDs and disabled preset.")
    }

    @MainActor static func checkLanguages(root: URL) throws {
        let app = Controller(root: root, autoPollOllama: false)
        precondition(AppLanguage.targets.count == 25 && !AppLanguage.targets.contains(.auto))
        precondition(app.settings.interfaceLanguage == .en && AppStrings.text("Settings") == "Settings")
        app.add([root.appendingPathComponent("one.pdf")])
        precondition(app.jobs[0].langIn == "auto" && app.jobs[0].langOut == "en")
        var draft = app.settings
        draft.defaultSource = .zh
        draft.defaultTarget = .hi
        try app.saveSettings(draft, keys: [:])
        app.setInterfaceLanguage(.vi)
        precondition(AppStrings.text("Settings") == "Cài đặt")
        let literal = "x{1}% – résumé"
        precondition(AppStrings.text("Pages {0}–{1}", [literal, 4]) == "Trang \(literal)–4")
        app.add([root.appendingPathComponent("two.epub")])
        precondition(app.jobs[0].langOut == "en" && app.jobs[1].langIn == "zh" && app.jobs[1].langOut == "hi")
        let saved = Controller(root: root, autoPollOllama: false)
        precondition(saved.settings.interfaceLanguage == .vi && saved.settings.defaultTarget == .hi)
        saved.setInterfaceLanguage(.ja)
        precondition(saved.settings.defaultSource == .zh && saved.settings.defaultTarget == .hi)
        precondition(AppStrings.text("Settings") != "Settings")
        saved.setInterfaceLanguage(.en)
        let legacy = try JSONDecoder().decode(Settings.self, from: Data("{}".utf8))
        precondition(legacy.interfaceLanguage == .en && legacy.defaultSource == .en && legacy.defaultTarget == .vi)
        draft.defaultSource = .hi
        precondition(!draft.validLanguages)
        draft.defaultTarget = .auto
        precondition(!draft.validLanguages)
        print("OK: Independent interface and document languages, safe interpolation and legacy preferences.")
    }

    @MainActor static func checkModeBoundPDFs(root: URL) throws {
        let app = Controller(root: root, autoPollOllama: false)
        let book = root.appendingPathComponent("Lecture_1")
        let chapters = book.appendingPathComponent("chapters")
        try FileManager.default.createDirectory(at: chapters, withIntermediateDirectories: true)
        let mono = book.appendingPathComponent("Lecture_1-vi-full.pdf")
        let oldDual = book.appendingPathComponent("Lecture_1-dual-full.pdf")
        let dualChapter = chapters.appendingPathComponent("part-dual.pdf")
        let monoChapter = chapters.appendingPathComponent("part.pdf")
        for file in [mono, oldDual, dualChapter, monoChapter] { try Data().write(to: file) }
        let old = try JSONDecoder().decode(PDFJob.self, from: JSONSerialization.data(withJSONObject: [
            "path": root.appendingPathComponent("Lecture_1.pdf").path, "mode": "dual",
            "bookDir": book.path, "result": book.path, "primaryFile": oldDual.path,
        ]))
        app.setMode(.mono)
        app.setEpubMode(.dual)
        precondition(old.mode == .dual && app.pdfForJob(old) == oldDual.path)
        var new = old
        new.mode = .mono
        precondition(app.pdfForJob(new) == nil)
        new.primaryFile = mono.path
        precondition(app.pdfForJob(new) == mono.path)
        let chapter = try JSONDecoder().decode(ChapterProgress.self, from: JSONSerialization.data(withJSONObject: [
            "index": 1, "id": "part", "title": "Part", "pages": 1, "status": "done", "file": dualChapter.path,
        ]))
        precondition(app.pdfForJob(new, chapter: chapter) == nil)
        var matching = chapter
        matching.file = monoChapter.path
        precondition(app.pdfForJob(new, chapter: matching) == monoChapter.path)
        new.mode = .both
        precondition(app.pdfForJob(new, dual: true) == nil)
        new.publishedFiles = [mono.lastPathComponent, oldDual.lastPathComponent]
        precondition(app.pdfForJob(new, dual: true) == oldDual.path)
        let russian = book.appendingPathComponent("Lecture_1-ru-full.pdf")
        try Data().write(to: russian)
        new.langOut = "ru"
        precondition(app.pdfForJob(new) == nil)
        new.primaryFile = russian.path
        new.publishedFiles = [russian.lastPathComponent, oldDual.lastPathComponent]
        precondition(app.pdfForJob(new) == russian.path && app.pdfForJob(new, dual: true) == oldDual.path)
        print("OK: PDF/EPUB modes are independent and result/chapter paths follow the pinned PDF mode.")
    }

    @MainActor static func checkWorkerLifecycle(root: URL) async throws {
        let work = root.appendingPathComponent("lifecycle")
        try FileManager.default.createDirectory(at: work, withIntermediateDirectories: true)
        let stub = #"""
        import fcntl, json, os, sys, time
        assert os.environ["DICH_UI_LANGUAGE"] == "en"
        from pathlib import Path
        def arg(key): return sys.argv[sys.argv.index(key) + 1]
        def emit(event, **kwargs): print(json.dumps(dict(event=event, **kwargs)), flush=True)
        root, stop = Path(arg("--root")), Path(arg("--stop"))
        with (root / "test-lock").open("w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with (root / "starts").open("a") as starts:
                engine = arg("--pdf-engine") if "--pdf-engine" in sys.argv else "absent"
                starts.write(f'{Path(arg("--file")).name} {engine}\n')
            emit("stage", stage="analyzing_layout", message="Mock layout", stage_current=0, stage_total=1)
            for i in range(90):
                if stop.exists():
                    emit("cancelled" if stop.stat().st_size else "paused", path=str(root), done=0, total=1)
                    raise SystemExit
                time.sleep(0.02)
            hints = dict(pages_to_review=[3, 7], source_retained_pages=[7]) if engine != "absent" else {}
            if engine == "fast": hints = dict(pages_to_review=[], source_retained_pages=[], unresolved_segments=2)
            emit("done", path=str(root), done=1, total=1, **hints)
        """#
        try Data(stub.utf8).write(to: work.appendingPathComponent("batch_translate.py"))
        let state = work.appendingPathComponent(".app-state")
        try FileManager.default.createDirectory(at: state, withIntermediateDirectories: true)
        let queue = state.appendingPathComponent("queue.json")
        let legacyQueue = try JSONSerialization.data(withJSONObject: [[
            "path": work.appendingPathComponent("legacy.pdf").path, "mode": "mono", "kind": "full",
            "phase": "paused", "done": 2, "total": 5,
        ]])
        try legacyQueue.write(to: queue)
        var controller = Controller(root: work, autoPollOllama: false)
        let legacyID = controller.jobs[0].id
        precondition(controller.jobs[0].pdfEngine == .fast && !controller.jobs[0].canChangePDFEngine)
        controller.add([work.appendingPathComponent("one.PDF"), work.appendingPathComponent("two.epub")])
        let deepID = controller.jobs[1].id
        precondition(controller.jobs[1].canChangePDFEngine)
        controller.setPDFEngine(.deep)
        precondition(controller.jobs.map(\.pdfEngine) == [.fast, .deep, .fast])
        for jobID in [legacyID, deepID] {
            controller.applyOptions(
                to: jobID, langIn: "en", langOut: "vi", mode: .mono, pdfEngine: .deep,
                pageRangeSpec: nil, selectedChapterIndices: nil, totalSourcePages: nil, startImmediately: false
            )
        }
        precondition(controller.jobs[1].pdfEngine == .deep)
        precondition(controller.jobs[0].pdfEngine == .fast && controller.jobs[0].phase == .paused)
        var worst = 0.0
        for turn in 0..<5 {
            controller.startJob(deepID)
            controller.start(.full)
            try await wait { controller.phase == .analyzingLayout }
            let t0 = ProcessInfo.processInfo.systemUptime
            controller.pause()
            worst = max(worst, ProcessInfo.processInfo.systemUptime - t0)
            precondition(controller.phase == .pausing)
            controller.pause()
            controller.start()
            try await wait(detail: { "turn=\(turn) running=\(controller.running) phase=\(controller.phase) msg=\(controller.message)" }) { !controller.running }
            precondition(controller.phase == .paused)
            if turn == 2 {
                try await wait {
                    guard let data = try? Data(contentsOf: queue),
                          let jobs = try? JSONDecoder().decode([PDFJob].self, from: data) else { return false }
                    return jobs.first { $0.id == deepID }?.phase == .paused
                }
                controller = Controller(root: work, autoPollOllama: false)
                precondition(controller.jobs.count == 3)
                precondition(controller.jobs[0].id == legacyID && controller.jobs[0].phase == .paused)
                precondition(controller.jobs[0].pdfEngine == .fast && controller.jobs[0].done == 2)
                precondition(controller.jobs[1].pdfEngine == .deep && controller.jobs[1].phase == .paused)
                precondition(!controller.jobs[1].canChangePDFEngine)
            }
        }
        controller.startJob(deepID)
        try await wait { controller.phase == .analyzingLayout }
        controller.cancel()
        controller.cancel()
        try await wait { !controller.running }
        precondition(controller.phase == .cancelled && controller.jobs[1].result == nil)
        controller.retry(deepID)
        try await wait { !controller.running }
        precondition(controller.jobs.count == 3 && controller.jobs.allSatisfy {
            $0.phase == .completed && $0.lastError == nil && $0.progressFraction == 1
        })
        let launches = try String(contentsOf: work.appendingPathComponent("starts"), encoding: .utf8).split(separator: "\n")
        precondition(launches == Array(repeating: "one.PDF deep", count: 7) + ["legacy.pdf fast", "two.epub absent"])
        let completed = controller.jobs[1]
        precondition(completed.canChangePDFEngine && completed.bookDir == work.path)
        precondition(completed.reviewPages == [3, 7] && completed.retainedPages == [7])
        let restored = try JSONDecoder().decode([PDFJob].self, from: Data(contentsOf: queue))
        precondition(restored[1].reviewPages == [3, 7] && restored[1].retainedPages == [7])
        precondition(restored[1].reviewBadge == "Pages to review · 2")
        precondition(restored[0].unresolvedSegments == 2 && restored[0].reviewBadge == "Segments to review · 2")
        precondition(restored[0].qualityReport?.path == work.appendingPathComponent(".work/quality-mono.json").path)
        precondition(restored[2].reviewBadge == nil && restored[2].qualityReport == nil)
        precondition(restored[2].reviewPages == nil && restored[2].retainedPages == nil)
        controller.applyOptions(
            to: deepID, langIn: "en", langOut: "vi", mode: .mono, pdfEngine: .fast,
            pageRangeSpec: nil, selectedChapterIndices: nil, totalSourcePages: nil, startImmediately: false
        )
        let reconfigured = controller.jobs[1]
        precondition(reconfigured.pdfEngine == .fast && reconfigured.phase == .queued)
        precondition(reconfigured.result == nil && reconfigured.bookDir == nil && reconfigured.done == 0)
        precondition(reconfigured.reviewPages == nil && reconfigured.retainedPages == nil)
        precondition(reconfigured.reviewBadge == nil && reconfigured.qualityReport == nil)
        precondition(worst < 0.2)
        print(String(format: "OK: five pause/resume cycles, queue reopen, cancel and serial launch. Deep stayed pinned, legacy PDF used fast, and EPUB received no engine. Worst Pause handler %.3f ms.", worst * 1000))
    }

    @MainActor static func checkOptionsAndTwoLevelControls(root: URL) async throws {
        precondition(Controller.validatePageRanges("1-5, 3-7, 10", maxPage: 12) == ("1-7, 10", nil))
        precondition(Controller.validatePageRanges("1-15", maxPage: 12).error != nil)
        precondition(Controller.validatePageRanges("0-3", maxPage: 12).error != nil)
        precondition(Controller.validatePageRanges("", maxPage: 12).error != nil)
        precondition(Controller.parseChapterRange("1-2, 4", maxChapter: 5) == Set([1, 2, 4]))
        precondition(Controller.parseChapterRange("0, 6", maxChapter: 5) == nil)

        let work = root.appendingPathComponent("options-controls")
        let fm = FileManager.default
        try fm.createDirectory(at: work, withIntermediateDirectories: true)
        let pdfOne = work.appendingPathComponent("book_one.pdf")
        let pdfTwo = work.appendingPathComponent("book_two.pdf")
        try Data("%PDF-1.4\n".utf8).write(to: pdfOne)
        try Data("%PDF-1.4\n".utf8).write(to: pdfTwo)

        let c = Controller(root: work, autoPollOllama: false)
        c.add([pdfOne, pdfTwo])
        precondition(c.jobs.count == 2)
        let job1 = c.jobs[0]
        c.openOptions(for: job1, isNew: false)
        precondition(c.configuringJob?.id == job1.id)
        c.applyOptions(
            to: job1.id,
            langIn: "ja",
            langOut: "en",
            mode: .mono,
            pdfEngine: .fast,
            pageRangeSpec: "1-5",
            selectedChapterIndices: nil,
            totalSourcePages: 12,
            startImmediately: false
        )
        precondition(c.configuringJob == nil)
        precondition(c.jobs[0].langIn == "ja" && c.jobs[0].langOut == "en")
        precondition(c.jobs[0].mode == .mono && c.jobs[0].pageRangeSpec == "1-5")
        precondition(c.jobs[0].totalSourcePages == 12 && c.jobs[0].languageBadge == "JA → EN")
        precondition(c.jobs[0].startedKind == nil)

        // Two-level chapter skip & retry
        let ch1 = try JSONDecoder().decode(ChapterProgress.self, from: Data(#"{"index":1,"id":"01_Ch1","title":"Ch 1","startPage":1,"endPage":2,"pages":2,"status":"pending"}"#.utf8))
        let ch2 = try JSONDecoder().decode(ChapterProgress.self, from: Data(#"{"index":2,"id":"02_Ch2","title":"Ch 2","startPage":3,"endPage":5,"pages":3,"status":"pending"}"#.utf8))
        c.jobs[0].chapters = [ch1, ch2]
        c.skipChapter(jobId: job1.id, chapter: c.jobs[0].chapters[0])
        precondition(c.jobs[0].chapters[0].status == "skipped")
        precondition((c.jobs[0].skippedChapterIds ?? []).contains("01_Ch1"))
        c.retryChapter(jobId: job1.id, chapter: c.jobs[0].chapters[0])
        precondition(c.jobs[0].chapters[0].status == "pending")
        precondition(!(c.jobs[0].skippedChapterIds ?? []).contains("01_Ch1"))
        try await wait { !c.running }

        // Cancel paused job keeping artifacts vs deleting artifacts
        let outDir1 = work.appendingPathComponent("output/book_one")
        try fm.createDirectory(at: outDir1.appendingPathComponent("chapters"), withIntermediateDirectories: true)
        try Data("part".utf8).write(to: outDir1.appendingPathComponent("chapters/01_Ch1.pdf"))
        c.jobs[0].bookDir = outDir1.path
        c.jobs[0].phase = .paused
        c.cancelAndRemoveJob(job1.id, deleteArtifacts: false)
        precondition(c.jobs.count == 1, "Expected 1 job remaining, got \(c.jobs.count)")
        precondition(fm.fileExists(atPath: outDir1.appendingPathComponent("chapters/01_Ch1.pdf").path), "Expected artifacts kept")

        let job2 = c.jobs[0]
        let outDir2 = work.appendingPathComponent("output/book_two")
        try fm.createDirectory(at: outDir2.appendingPathComponent("chapters"), withIntermediateDirectories: true)
        try Data("part".utf8).write(to: outDir2.appendingPathComponent("chapters/01_Ch1.pdf"))
        c.jobs[0].bookDir = outDir2.path
        c.jobs[0].phase = .paused
        c.cancelAndRemoveJob(job2.id, deleteArtifacts: true)
        precondition(c.jobs.isEmpty, "Expected empty queue, got \(c.jobs.count)")
        try await wait { !fm.fileExists(atPath: outDir2.path) }
        print("OK: Print-style options, page/chapter validation, chapter skip/retry, and paused-job cancel-with-cleanup.")
    }

    @MainActor static func wait(line: UInt = #line, detail: () -> String = { "" }, _ condition: () -> Bool) async throws {
        for _ in 0..<750 {
            if condition() { return }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        preconditionFailure("Timed out waiting for controller state at line \(line) \(detail())")
    }
}
