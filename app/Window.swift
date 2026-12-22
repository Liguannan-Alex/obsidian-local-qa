import AppKit
import SwiftUI
import Foundation
import Darwin
import UniformTypeIdentifiers

// The UI never opens a vault file. The bridge is the only provider of local data.
private enum Runtime {
    private static let built: [String:String] = {
        guard let url = Bundle.main.url(forResource: "runtime", withExtension: "json"),
              let data = try? Data(contentsOf: url) else { return [:] }
        return (try? JSONDecoder().decode([String:String].self, from: data)) ?? [:]
    }()
    static let vaultKey = "selectedVaultPath"
    static let environment = ProcessInfo.processInfo.environment
    static let model = option("NOTES_MODEL") ?? "muse-glimmer-1.5:latest"
    static let skipped: Set<String> = {
        var names: Set<String> = [
            "_secure", "_private", "private", "私密", "隐私", "私有", "_assets", "_exports",
            "_meta", "__macosx", "node_modules", "__pycache__", "cache", "_cache", "caches", "缓存"
        ]
        if CommandLine.arguments.dropFirst().first == "--self-test" { return names }
        for value in (option("NOTES_EXCLUDE") ?? "").split(separator: ":") {
            names.insert(String(value).trimmingCharacters(in: .whitespacesAndNewlines)
                            .precomposedStringWithCompatibilityMapping.lowercased())
        }
        return names
    }()
    static func option(_ name: String) -> String? {
        guard let value = environment[name] ?? built[name], !value.isEmpty else { return nil }
        return value
    }

    // Never fall back to a working directory or a saved vault for command-line checks.
    static func directory(_ path: String) -> String? {
        guard path.hasPrefix("/"), !path.hasPrefix("//"), !path.contains("\0") else { return nil }
        let parts = path.split(separator: "/")
        guard !parts.isEmpty, parts.allSatisfy({
            let name = String($0).precomposedStringWithCompatibilityMapping.lowercased()
            return !name.hasPrefix(".") && !["_secure", "_private", "node_modules"].contains(name)
        }) else { return nil }
        let dir = URL(fileURLWithPath: path, isDirectory: true)
        guard let attr = try? FileManager.default.attributesOfItem(atPath: dir.path),
              attr[.type] as? FileAttributeType == .typeDirectory else { return nil }
        // Foundation abbreviates the temporary directory, while Python uses
        // its physical path. Compare canonical paths before opening a link.
        guard let physical = realpath(dir.path, nil) else { return nil }
        defer { free(physical) }
        let resolved = String(cString: physical)
        guard resolved != "/", !resolved.split(separator: "/").contains(where: {
            $0.hasPrefix(".") || $0.lowercased() == "_secure"
        }) else { return nil }
        let home = FileManager.default.homeDirectoryForCurrentUser.resolvingSymlinksInPath().path
        guard home != resolved, !home.hasPrefix(resolved + "/") else { return nil }
        return resolved + "/"
    }

    static func python() throws -> URL {
        let preferred = option("PYTHON_BIN")
        let options = [preferred, "/opt/homebrew/bin/python3", "/usr/local/bin/python3",
                       "/Library/Frameworks/Python.framework/Versions/Current/bin/python3", "/usr/bin/python3"]
        for path in options.compactMap({ $0 }) where path.hasPrefix("/") {
            guard FileManager.default.isExecutableFile(atPath: path) else { continue }
            let probe = Process()
            probe.executableURL = URL(fileURLWithPath: path)
            probe.arguments = ["-I", "-B", "-c", "import sys; sys.exit(sys.version_info < (3,11))"]
            probe.standardOutput = FileHandle.nullDevice
            probe.standardError = FileHandle.nullDevice
            do { try probe.run() } catch { continue }
            probe.waitUntilExit()
            if probe.terminationStatus == 0, let url = probe.executableURL { return url }
        }
        throw PipeFailure.launch
    }
}

private struct Source: Decodable, Sendable {
    let title: String
    let path: String
    let line: Int?
    let snippet: String?
    let kind: String?
    let url: String?
}

private struct ReadingPart: Decodable, Sendable {
    var title: String?
    var body: String

    var heading: String { title?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "" }
    var copyText: String {
        heading.isEmpty ? body : heading + "\n" + body
    }
}

private struct Reply: Decodable, Sendable {
    let ok: Bool
    var error: String?
    var count: Int?
    var updated: Int?
    var removed: Int?
    var skipped: Int?
    var answer: String?
    var sources: [Source]?
    var canSave: Bool?
    var canFollow: Bool?
    var sections: [ReadingPart]?

    // Headings are optional. A 1.0 reply still renders and copies as plain text.
    var parts: [ReadingPart] {
        let readable = (sections ?? []).filter { !$0.body.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty }
        if !readable.isEmpty { return readable }
        guard let answer, !answer.isEmpty else { return [] }
        return [ReadingPart(body: answer)]
    }
    var copyText: String { parts.map(\.copyText).joined(separator: "\n\n") }
    func hasReading(_ op: Op) -> Bool {
        (op == .ask || op == .summary) && !parts.isEmpty &&
            (canSave == true || canFollow == true || sections?.isEmpty == false)
    }
    var path: String?
    var url: String?
}

private enum Op: String, Encodable, Sendable {
    case status, ask, search, recent, summary, save
    var progress: String {
        switch self {
        case .status: return "正在核对本地索引"
        case .ask: return "正在检索笔记并生成回答"
        case .search: return "正在查找原文"
        case .recent: return "正在读取最近的收件箱条目"
        case .summary: return "正在整理这篇笔记"
        case .save: return "正在保存草稿"
        }
    }
}

private struct Request: Encodable, Sendable {
    let op: Op
    var q: String?
    var path: String?
    var followup: Bool?
    func encoded() throws -> Data {
        var data = try JSONEncoder().encode(self)
        data.append(0x0a)
        return data
    }
}

// Work only with the URL text supplied by Finder. Never resolve a bookmark,
// symlink, security scope, file contents or file-system attributes in the UI.
private func validPath(_ path: String, forDrop: Bool) -> Bool {
    let parts = path.components(separatedBy: "/")
    guard let last = parts.last, last.lowercased().hasSuffix(".md"),
          !["agents.md", "claude.md", "gemini.md", "copilot-instructions.md"].contains(last.lowercased()),
          !["wiki/schema.md", "wiki/02-wiki/index.md", "wiki/02-wiki/log.md"].contains(path.lowercased()),
          !forDrop || !last.hasPrefix("本地问答-") else { return false }
    for (i, item) in parts.dropLast().enumerated() where item.lowercased() == "00_inbox" {
        if i != 0 || item != "00_Inbox" { return false }
    }
    return parts.allSatisfy { original in
        let part = original.precomposedStringWithCompatibilityMapping.lowercased()
        return !part.isEmpty && !part.hasPrefix(".") && !part.contains("/") && !part.contains("\\")
            && part.rangeOfCharacter(from: .controlCharacters) == nil
            && !Runtime.skipped.contains(part)
    }
}

private func checkedDrop(_ data: Data?, root: String) -> String? {
    guard let data, data.count < 32_768, let text = String(data: data, encoding: .utf8),
          let u = URLComponents(string: text), u.scheme == "file",
          ["", "localhost"].contains(u.host?.lowercased() ?? ""),
          u.query == nil, u.fragment == nil, u.port == nil, u.user == nil, u.password == nil,
          !u.percentEncodedPath.lowercased().contains("%2f") else { return nil }
    var file = u.path
    for alias in ["/tmp/", "/var/"] where file.hasPrefix(alias) && root.hasPrefix("/private" + alias) {
        file = "/private" + file
    }
    guard file.hasPrefix(root) else { return nil }
    let path = String(file.dropFirst(root.count))
    return validPath(path, forDrop: true) ? path : nil
}

private func checkedLink(_ text: String?, path: String, root: String) -> URL? {
    guard let text, let u = URLComponents(string: text),
          u.scheme == "obsidian", u.host == "open", u.path.isEmpty,
          u.port == nil, u.user == nil, u.password == nil, u.fragment == nil,
          let args = u.queryItems, args.count == 1, args[0].name == "path",
          args[0].value == root + path, validPath(path, forDrop: false) else { return nil }
    return u.url
}

private enum PipeFailure: Error {
    case closed, lost, invalid, launch
    var text: String {
        switch self {
        case .closed: return "本地助手已退出，请重新打开窗口。"
        case .lost: return "本地助手断开了连接，请重试。若正在保存，请先检查草稿目录。"
        case .invalid: return "本地助手返回的内容无法读取，请重试。"
        case .launch: return "未能启动本地助手，请检查 Python 3.11 或更高版本及应用内的脚本。"
        }
    }
}

// Serial transactions make save apply to the last completed answer. The shutdown
// path must not wait on the same queue, since a model may still be generating.
private final class Backend: @unchecked Sendable {
    static let shared = Backend()
    private let queue = DispatchQueue(label: "local.notes.bridge", qos: .userInitiated)
    private let lock = NSLock()
    private var child: Child?
    private var closing = false

    private final class Child {
        let process = Process()
        let input = Pipe()
        let output = Pipe()
        let root: String
        init(root: String) throws {
            self.root = root
            guard let helper = Bundle.main.url(forResource: "bridge", withExtension: "py", subdirectory: "src")
                else { throw PipeFailure.launch }
            process.executableURL = try Runtime.python()
            // -B avoids modifying the signed bundle after launch.
            process.arguments = ["-I", "-u", "-B", helper.path]
            process.currentDirectoryURL = helper.deletingLastPathComponent()
            var clean = Runtime.environment.filter { ["HOME", "USER", "LOGNAME", "TMPDIR", "SHELL"].contains($0.key) }
            clean["LANG"] = "en_US.UTF-8"
            clean["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
            clean["NOTES_VAULT"] = String(root.dropLast())
            clean["NOTES_MODEL"] = Runtime.model
            clean["NOTES_OLLAMA"] = Runtime.option("NOTES_OLLAMA")
            clean["NOTES_EXCLUDE"] = Runtime.option("NOTES_EXCLUDE")
            process.environment = clean
            process.standardInput = input
            process.standardOutput = output
            process.standardError = FileHandle.nullDevice
            do { try process.run() } catch { throw PipeFailure.launch }
        }
        func close() {
            try? input.fileHandleForWriting.close()
        }
        func transact(_ request: Request) throws -> Reply {
            let data = try request.encoded()
            try input.fileHandleForWriting.write(contentsOf: data)
            return try Backend.read(output.fileHandleForReading)
        }
    }

    static func read(_ output: FileHandle) throws -> Reply {
        var buffer = Data()
        var bytes = [UInt8](repeating: 0, count: 16 * 1024)
        while true {
            let n = Darwin.read(output.fileDescriptor, &bytes, bytes.count)
            if n < 0 && errno == EINTR { continue }
            guard n > 0 else { throw PipeFailure.lost }
            buffer.append(contentsOf: bytes.prefix(n))
            guard buffer.count <= 16 * 1024 * 1024 else { throw PipeFailure.invalid }
            if let marker = bytes.prefix(n).firstIndex(of: 0x0a) {
                guard marker == n - 1, let response = try? JSONDecoder().decode(Reply.self, from: buffer) else {
                    throw PipeFailure.invalid
                }
                return response
            }
        }
    }

    private func connection(_ op: Op, root: String, following: Bool = false) throws -> Child {
        lock.lock()
        defer { lock.unlock() }
        guard !closing else { throw PipeFailure.closed }
        if let existing = child, existing.process.isRunning {
            if existing.root == root { return existing }
            existing.close()
            child = nil
        }
        guard op != .save && !following else { throw PipeFailure.lost }
        let next = try Child(root: root)
        child = next
        return next
    }

    private func disconnect(final: Bool) {
        lock.lock()
        closing = final || closing
        let existing = child
        child = nil
        lock.unlock()
        existing?.close()
    }

    func shutdown() { disconnect(final: true) }

    func liveCheck() throws {
        guard let given = Runtime.environment["NOTES_VAULT"], let root = Runtime.directory(given) else {
            print("Set NOTES_VAULT to the absolute path of the demo vault.")
            throw PipeFailure.invalid
        }
        let c = try connection(.status, root: root)
        defer { shutdown(); c.process.waitUntilExit() }
        let status = try c.transact(Request(op: .status))
        guard status.ok, let total = status.count, total > 0 else { throw PipeFailure.invalid }
        let result = try c.transact(Request(op: .search, q: "曝光三角"))
        guard result.ok, let sources = result.sources, !sources.isEmpty,
              sources.allSatisfy({ checkedLink($0.url, path: $0.path, root: root) != nil }) else { throw PipeFailure.invalid }
        print("Bridge OK · indexed \(total) · valid note links \(sources.count)")
    }

    func send(_ request: Request, root: String, done: @escaping @MainActor @Sendable (Reply) -> Void) {
        queue.async { [self] in
            let result: Reply
            do { result = try connection(request.op, root: root, following: request.followup == true).transact(request) }
            catch {
                disconnect(final: false)
                result = Reply(ok: false, error: ((error as? PipeFailure) ?? .lost).text)
            }
            DispatchQueue.main.async { done(result) }
        }
    }
}

@MainActor
private final class Store: ObservableObject {
    @Published var root: String?
    @Published var selecting = false
    @Published var hovering = false
    @Published var receiving = false
    @Published var confirm = false
    @Published var copied = false
    @Published var startedAt = Date()
    @Published var question = ""
    @Published var busy: Op?
    @Published var result: Reply?
    @Published var title = ""
    @Published var message: String?
    @Published var indexCount: Int?
    @Published var indexDetail = ""
    @Published var saved: Reply?
    @Published var page = UUID()
    @Published var sourcesExpanded = true
    @Published var readingAnswer = false
    @Published private(set) var followPage: UUID?
    private var previousInput = ""

    private var started = false

    var ready: Bool { busy == nil && !receiving && !selecting }
    var vaultName: String {
        guard let root else { return "笔记问答" }
        return root.split(separator: "/").last.map(String.init) ?? "笔记问答"
    }
    var trimmed: String { question.trimmingCharacters(in: .whitespacesAndNewlines) }
    var hasText: Bool { !trimmed.isEmpty }
    var answer: String { result?.copyText ?? "" }
    var mayFollow: Bool { readingAnswer && result?.canFollow == true }
    var following: Bool { mayFollow && followPage == page }

    func toggleFollow() {
        guard ready && mayFollow else { return }
        if following {
            if trimmed.isEmpty { question = previousInput }
            previousInput = ""
            followPage = nil
        } else {
            previousInput = question
            question = ""
            followPage = page
        }
    }

    // A continuation is opt-in, scoped to one rendered answer and consumed once.
    func prepare(_ op: Op, source: Source? = nil) -> Request {
        let continuation = op == .ask && following
        let request = Request(op: op, q: op == .ask || op == .search ? trimmed : nil,
                              path: source?.path, followup: continuation ? true : nil)
        if op != .save && op != .status {
            followPage = nil
            previousInput = ""
        }
        return request
    }

    func present(_ reply: Reply, for op: Op, heading: String) {
        if op == .save {
            result?.canSave = false
            saved = reply
            return
        }
        result = reply
        saved = nil
        readingAnswer = reply.hasReading(op)
        sourcesExpanded = !readingAnswer
        title = heading
        copied = false
        followPage = nil
        previousInput = ""
        page = UUID()
    }

    var sources: [Source] { result?.sources ?? [] }

    func start() {
        guard !started else { return }
        started = true
        let previous = Runtime.environment["NOTES_VAULT"] ?? UserDefaults.standard.string(forKey: Runtime.vaultKey)
        if let previous, let folder = Runtime.directory(previous) {
            connect(folder)
        } else {
            if previous != nil { message = "原来的笔记库无法访问，请重新选择文件夹。" }
            DispatchQueue.main.async { [weak self] in self?.chooseVault() }
        }
    }
    func chooseVault() {
        guard ready && !confirm else { return }
        selecting = true
        let panel = NSOpenPanel()
        panel.title = "选择笔记库"
        panel.prompt = "使用此笔记库"
        panel.message = "选择 Obsidian 笔记库的根文件夹。只检索其中的 Markdown，跳过隐藏目录和 _secure。"
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.canCreateDirectories = false
        panel.allowsMultipleSelection = false
        panel.resolvesAliases = false
        panel.begin { [weak self] response in
            guard let self else { return }
            self.selecting = false
            guard response == .OK, let url = panel.url else { return }
            guard url.isFileURL, let chosen = Runtime.directory(url.path) else {
                self.message = "请选取可访问、非隐藏的笔记库文件夹。"
                return
            }
            UserDefaults.standard.set(chosen, forKey: Runtime.vaultKey)
            self.connect(chosen)
        }
    }
    // Switching folders must not carry text, sources, or follow-ups across vaults.
    func connect(_ folder: String) {
        root = folder
        result = nil
        saved = nil
        title = ""
        question = ""
        previousInput = ""
        followPage = nil
        indexCount = nil
        indexDetail = ""
        readingAnswer = false
        sourcesExpanded = true
        copied = false
        page = UUID()
        dispatch(.status)
    }
    func dispatch(_ op: Op, source: Source? = nil) {
        guard ready, let root else { return }
        let query = trimmed
        let usesQuery = op == .ask || op == .search
        guard !usesQuery || !query.isEmpty else { return }
        if op == .save && (result?.canSave != true || saved != nil) { return }
        if op == .summary && source == nil { return }
        let request = prepare(op, source: source)
        startedAt = Date()
        busy = op
        message = nil
        Backend.shared.send(request, root: root) { [weak self] r in
            guard let self else { return }
            self.busy = nil
            guard r.ok else {
                self.result?.canSave = false
                self.result?.canFollow = false
                self.followPage = nil
                self.previousInput = ""
                self.message = r.error ?? "操作未完成，请重试。"
                return
            }
            if let count = r.count { self.indexCount = count }
            switch op {
            case .status:
                self.indexDetail = "更新 \(r.updated ?? 0) 篇    移除 \(r.removed ?? 0) 篇    跳过 \(r.skipped ?? 0) 篇"
            default:
                let heading = switch op {
                case .recent: "收件箱 · 最近 20 篇"
                case .summary: "笔记整理 · " + (source?.title ?? "")
                case .search: "原文检索 · " + query
                default: query
                }
                self.present(r, for: op, heading: heading)
            }
        }
    }
    func receive(_ items: [NSItemProvider]) -> Bool {
        guard let root else { message = "请先选择笔记库。"; return false }
        guard ready && !confirm else {
            message = "请等待当前操作完成，再拖入笔记。"
            return false
        }
        let id = UTType.fileURL.identifier
        guard items.count == 1, let item = items.first, item.hasItemConformingToTypeIdentifier(id) else {
            message = "一次只能拖入一篇本库的 .md 笔记。"
            return false
        }
        message = nil
        receiving = true
        item.loadDataRepresentation(forTypeIdentifier: id) { [weak self] bytes, _ in
            let relative = checkedDrop(bytes, root: root)
            DispatchQueue.main.async { [weak self] in
                guard let self else { return }
                self.receiving = false
                guard let relative, let file = relative.split(separator: "/").last else {
                    self.message = "只接受本库可读范围内的 .md 笔记，隐藏目录和库外文件无法整理。"
                    return
                }
                let item = Source(title: String(file.dropLast(3)), path: relative, line: nil,
                                  snippet: nil, kind: nil, url: nil)
                self.dispatch(.summary, source: item)
            }
        }
        return true
    }

    func openNote(_ url: String?, path: String) {
        guard let root, let url = checkedLink(url, path: path, root: root), NSWorkspace.shared.open(url) else {
            message = "无法打开笔记，请在 Obsidian 中核对路径。"
            return
        }
        message = nil
    }
}

private let accent = Color(nsColor: NSColor(name: nil) { app in
    app.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua
        ? NSColor(red: 0.30, green: 0.82, blue: 0.74, alpha: 1)
        : NSColor(red: 0.02, green: 0.40, blue: 0.37, alpha: 1)
})

private struct SourceRow: View {
    let item: Source
    let number: Int
    @ObservedObject var store: Store
    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 9) {
                Text("[\(number)]")
                    .font(.system(.callout, design: .monospaced, weight: .semibold))
                    .foregroundStyle(accent)
                Button {
                    store.openNote(item.url, path: item.path)
                } label: {
                    Text(verbatim: item.title).font(.headline)
                        .multilineTextAlignment(.leading).lineLimit(2)
                }
                .buttonStyle(.plain)
                .help(item.path)
                Spacer(minLength: 4)
                Button("整理这篇") { store.dispatch(.summary, source: item) }
                    .disabled(!store.ready)
                Button { store.openNote(item.url, path: item.path) } label: {
                    Label("打开原文", systemImage: "arrow.up.right.square")
                }
            }
            HStack(spacing: 10) {
                if let kind = item.kind, !kind.isEmpty {
                    Text(verbatim: kind).foregroundStyle(accent)
                }
                if let line = item.line, line > 0 {
                    Text("第 \(line) 行").layoutPriority(1)
                }
                Text(verbatim: item.path).lineLimit(1).truncationMode(.middle).help(item.path)
            }
            .font(.callout).foregroundStyle(.secondary).textSelection(.enabled)
            if let snippet = item.snippet, !snippet.isEmpty {
                Text(verbatim: snippet).lineSpacing(4).lineLimit(6)
                    .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
        }
        .padding(16)
        .background(Color(nsColor: .controlBackgroundColor), in: RoundedRectangle(cornerRadius: 12))
        .overlay(RoundedRectangle(cornerRadius: 12).stroke(.quaternary))
    }
}

private struct Desk: View {
    @StateObject private var store = Store()
    @FocusState private var editing: Bool

    private var header: some View {
        HStack(spacing: 12) {
            Image(systemName: "books.vertical.fill")
                .font(.system(size: 24)).foregroundStyle(accent)
                .frame(width: 43, height: 43)
                .background(accent.opacity(0.10), in: RoundedRectangle(cornerRadius: 12))
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: store.vaultName).font(.title2.bold()).lineLimit(1).truncationMode(.middle)
                Text("本库 Markdown 笔记 · 收件箱单列最近 20 篇").lineLimit(1)
                    .font(.callout).foregroundStyle(.secondary)
            }
            Spacer()
            Button { store.chooseVault() } label: {
                Label(store.root == nil ? "选择笔记库" : "切换库", systemImage: "folder")
            }
            Button { store.dispatch(.recent) } label: {
                Label("收件箱", systemImage: "tray")
            }
            .disabled(store.root == nil).help("查看 00_Inbox 最近 20 篇，不纳入主索引")
            Button { store.dispatch(.status) } label: {
                Label("刷新索引", systemImage: "arrow.clockwise")
            }.disabled(store.root == nil).help("检查新写、修改或移除的笔记")
        }
        .controlSize(.large)
        .disabled(!store.ready)
    }

    private var composer: some View {
        HStack(spacing: 10) {
            Image(systemName: "magnifyingglass").foregroundStyle(.secondary)
            TextField(store.following ? "追问上一条回答" : "输入问题或原文关键词", text: $store.question)
                .textFieldStyle(.plain).font(.system(size: 16))
                .autocorrectionDisabled(true)
                .focused($editing).onSubmit { store.dispatch(.ask) }
            if store.hasText {
                Button { store.question = ""; editing = true } label: {
                    Image(systemName: "xmark.circle.fill").foregroundStyle(.secondary)
                }.buttonStyle(.plain).accessibilityLabel("清空输入")
            }
            if store.mayFollow {
                Button {
                    store.toggleFollow()
                    editing = true
                } label: {
                    Label(store.following ? "取消追问" : "接着问",
                          systemImage: store.following ? "xmark" : "arrowshape.turn.up.left")
                }
                .disabled(!store.ready)
                .help(store.following ? "恢复独立提问" : "只让下一次提问承接当前回答")
            }
            Button("搜原文") { store.dispatch(.search) }
                .keyboardShortcut(.return, modifiers: [.command])
                .help("按 ⌘↩ 查找原文")
                .disabled(!store.hasText || !store.ready)
            Button { store.dispatch(.ask) } label: {
                Label(store.following ? "追问" : "提问", systemImage: "arrow.up")
            }
            .buttonStyle(.borderedProminent).tint(accent)
            .help(store.following ? "按回车追问这条回答" : "按回车独立提问")
            .disabled(!store.hasText || !store.ready)
        }
        .controlSize(.large)
        .padding(.leading, 16).padding(.trailing, 10).padding(.vertical, 10)
        .background(Color(nsColor: .textBackgroundColor), in: RoundedRectangle(cornerRadius: 15))
        .overlay(RoundedRectangle(cornerRadius: 15).stroke(editing ? accent.opacity(0.7) : .secondary.opacity(0.22)))
    }

    private var welcome: some View {
        VStack(spacing: 16) {
            Image(systemName: "text.book.closed").font(.system(size: 44, weight: .light)).foregroundStyle(accent)
            Text("从记下来的想法开始").font(.title2.weight(.semibold))
            Text("按回车提问，按 ⌘↩ 搜原文。点开来源就能回到 Obsidian。")
                .foregroundStyle(.secondary)
            HStack(spacing: 10) {
                ForEach(["曝光三角", "快门和光圈有什么关系", "我该怎么学习摄影"], id: \.self) { example in
                    Button(example) {
                        store.question = example
                        editing = true
                    }
                }
            }.controlSize(.large)
        }
        .padding(24).frame(maxWidth: .infinity, maxHeight: .infinity)
    }

    private var passage: some View {
        VStack(alignment: .leading, spacing: 15) {
            ForEach(Array((store.result?.parts ?? []).enumerated()), id: \.offset) { _, part in
                VStack(alignment: .leading, spacing: 5) {
                    if !part.heading.isEmpty {
                        Text(verbatim: part.heading)
                            .font(.system(size: 16, weight: .semibold)).foregroundStyle(accent)
                            .fixedSize(horizontal: false, vertical: true)
                    }
                    Text(verbatim: part.body)
                        .font(.system(size: 15)).lineSpacing(5)
                        .fixedSize(horizontal: false, vertical: true)
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .textSelection(.enabled)
    }

    private var actions: some View {
        HStack(spacing: 10) {
            Button {
                let board = NSPasteboard.general
                board.clearContents()
                store.copied = board.setString(store.answer, forType: .string)
            } label: {
                Label(store.copied ? "已复制" : "复制", systemImage: store.copied ? "checkmark" : "doc.on.doc")
            }
            if store.result?.canSave == true {
                Button { store.confirm = true } label: {
                    Label("存为草稿…", systemImage: "square.and.arrow.down")
                }.disabled(!store.ready)
            }
            if let saved = store.saved {
                Label("草稿已保存", systemImage: "checkmark.circle").foregroundStyle(accent)
                if let path = saved.path {
                    Button("打开草稿") { store.openNote(saved.url, path: path) }.help(path)
                }
            }
            Spacer()
            if store.readingAnswer && !store.sources.isEmpty {
                Button {
                    store.sourcesExpanded.toggle()
                } label: {
                    Label("\(store.sourcesExpanded ? "收起" : "展开")原文 · \(store.sources.count) 条",
                          systemImage: store.sourcesExpanded ? "chevron.up" : "chevron.down")
                }
                .buttonStyle(.plain).foregroundStyle(accent)
                .help("按正文中的编号核对笔记和行号")
            }
        }
    }

    private var reading: some View {
        ScrollView {
            LazyVStack(alignment: .leading, spacing: 14) {
                Text(verbatim: store.title)
                    .font(.title2.weight(.semibold)).textSelection(.enabled)
                if !store.answer.isEmpty {
                    passage
                    actions
                }
                if !store.sources.isEmpty {
                    if !store.readingAnswer {
                        HStack {
                            Text("原文").font(.headline)
                            Text("\(store.sources.count) 条").foregroundStyle(.secondary)
                        }.padding(.top, 6)
                    }
                    if store.sourcesExpanded {
                        ForEach(Array(store.sources.enumerated()), id: \.offset) { n, source in
                            SourceRow(item: source, number: n + 1, store: store)
                        }
                    }
                } else if store.answer.isEmpty {
                    Text("没有找到可显示的笔记。").foregroundStyle(.secondary)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 26).padding(.vertical, 18)
        }.id(store.page)
    }

    @ViewBuilder private var inputHint: some View {
        if store.following && !store.hovering && !store.receiving {
            HStack(spacing: 6) {
                Label("追问", systemImage: "arrowshape.turn.up.left.fill").foregroundStyle(accent)
                Text(verbatim: store.title).lineLimit(1).truncationMode(.tail).help(store.title)
                Spacer()
                Text("仅本次提问承接上文").foregroundStyle(.secondary)
            }
        } else {
            Label(store.receiving ? "正在核对笔记路径" : (store.hovering
                    ? "松开鼠标，整理这篇笔记"
                    : "从 Finder 拖入本库的一篇 .md 笔记即可整理，隐藏目录和库外文件除外"),
                  systemImage: "arrow.down.doc")
                .foregroundStyle(store.hovering ? accent : Color.secondary)
        }
    }

    var body: some View {
        VStack(spacing: 0) {
            VStack(spacing: 16) {
                header
                if store.root != nil {
                    composer
                    inputHint
                        .font(.callout).frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.top, -6)
                }
                if let op = store.busy {
                    HStack {
                        ProgressView().controlSize(.small)
                        Text(op.progress).foregroundStyle(.secondary)
                        Text(store.startedAt, style: .timer).monospacedDigit().foregroundStyle(accent).fixedSize()
                        if op == .ask || op == .summary {
                            Text("首次生成可能需要几十秒").foregroundStyle(.secondary).font(.callout)
                        }
                        Spacer()
                    }
                }
                if let error = store.message {
                    HStack(alignment: .top) {
                        Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange)
                        Text(verbatim: error).lineLimit(4).textSelection(.enabled)
                        Spacer()
                        Button { store.message = nil } label: {
                            Image(systemName: "xmark")
                        }.buttonStyle(.plain).accessibilityLabel("关闭提示")
                    }
                }
            }.padding(.horizontal, 26).padding(.vertical, 18)
            Divider()
            if store.root == nil {
                VStack(spacing: 16) {
                    Image(systemName: "folder.badge.plus").font(.system(size: 44, weight: .light)).foregroundStyle(accent)
                    Text("选择你的 Obsidian 笔记库").font(.title2.weight(.semibold))
                    Text("在本机搜索和提问。仅在确认保存后才新建草稿。").foregroundStyle(.secondary)
                    Button("选择文件夹…") { store.chooseVault() }
                        .buttonStyle(.borderedProminent).controlSize(.large)
                        .tint(accent).disabled(store.selecting)
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else if store.result == nil { welcome } else { reading }
            Divider()
            HStack(spacing: 7) {
                Label("本机推理 · \(Runtime.model)", systemImage: "lock").lineLimit(1).truncationMode(.middle)
                Spacer()
                if let n = store.indexCount {
                    Text("索引 \(n) 篇").help(store.indexDetail)
                    if !store.indexDetail.isEmpty {
                        Text("·").foregroundStyle(.tertiary)
                        Text(store.indexDetail).lineLimit(1)
                    }
                }
            }
            .font(.callout).foregroundStyle(.secondary)
            .padding(.horizontal, 24).padding(.vertical, 12)
        }
        .frame(minWidth: 720, minHeight: 490)
        .overlay {
            if store.hovering {
                RoundedRectangle(cornerRadius: 16)
                    .stroke(accent, style: StrokeStyle(lineWidth: 2, dash: [8, 5]))
                    .padding(5).allowsHitTesting(false)
            }
        }
        .contentShape(Rectangle())
        .onDrop(of: [UTType.fileURL], isTargeted: $store.hovering) { store.receive($0) }
        .onAppear { editing = true; store.start() }
        .alert("把当前回答存入笔记库？", isPresented: $store.confirm) {
            Button("取消", role: .cancel) {}
            Button("保存草稿") { store.dispatch(.save) }
        } message: {
            Text("将在 synthesis 目录新建一篇待审草稿，保留原笔记。若笔记库已开启同步，草稿也可能同步。")
        }
    }
}

private final class Delegate: NSObject, NSApplicationDelegate {
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { true }
    func applicationWillTerminate(_ notification: Notification) { Backend.shared.shutdown() }
}

private struct NotesApp: App {
    @NSApplicationDelegateAdaptor(Delegate.self) private var delegate
    var body: some Scene {
        Window("笔记问答", id: "notes") { Desk() }
            .defaultSize(width: 910, height: 710)
            .windowResizability(.contentMinSize)
    }
}

@MainActor
private func selfTest() throws {
    let root = "/DemoPhotographyVault/"
    func droppedPath(_ bytes: Data) -> String? { checkedDrop(bytes, root: root) }
    func noteURL(_ link: String?, path: String) -> URL? { checkedLink(link, path: path, root: root) }
    let p = "摄影基础/示例 01 # &.md"
    var link = URLComponents()
    link.scheme = "obsidian"
    link.host = "open"
    link.queryItems = [URLQueryItem(name: "path", value: root + p)]
    guard noteURL(link.string, path: p) != nil,
          noteURL(link.string, path: "other.md") == nil,
          noteURL("https://open?path=a", path: "a.md") == nil,
          noteURL((link.string ?? "") + "&file=b.md", path: p) == nil else { throw PipeFailure.invalid }
    guard checkedLink(link.string, path: p, root: "/DifferentVault/") == nil else { throw PipeFailure.invalid }
    for banned in ["../example.md", "_secure/example.md", "dir/.config/test.md", "bad.txt"] {
        link.queryItems = [URLQueryItem(name: "path", value: root + banned)]
        guard noteURL(link.string, path: banned) == nil else { throw PipeFailure.invalid }
    }
    func fakeDrop(_ path: String) -> Data {
        var file = URLComponents()
        file.scheme = "file"
        file.host = ""
        file.path = root + path
        return Data((file.string ?? "").utf8)
    }
    let tmpRoot = "/private" + "/tmp/Photo Vault/"
    let drop = Data("file:///tmp/Photo%20Vault/check.md".utf8)
    guard checkedDrop(drop, root: tmpRoot) == "check.md",
          checkedDrop(drop, root: root) == nil else { throw PipeFailure.invalid }
    guard droppedPath(fakeDrop(p)) == p, droppedPath(fakeDrop("顶层.md")) == "顶层.md",
          droppedPath(fakeDrop("笔记/目录/主题.md")) == "笔记/目录/主题.md",
          checkedDrop(fakeDrop(p), root: "/另一个库/") == nil,
          droppedPath(Data("file:///tmp/example.md".utf8)) == nil,
          droppedPath(Data(("file://elsewhere" + root + "wiki/a.md").utf8)) == nil,
          droppedPath(Data(("file://" + root + "wiki/%2e%2e/no.md").utf8)) == nil,
          droppedPath(Data(("https://host" + root + "wiki/a.md").utf8)) == nil else { throw PipeFailure.invalid }
    for path in ["wiki/.hidden/a.md", "摄影/_SeCuRe/no.md", "node_modules/bar.md", "../foo.md",
                 "参考/../foo.md", "wiki/bad.txt", "wiki/．．/bad.md", "wiki/a\\b.md", "wiki//bad.md"] {
        guard droppedPath(fakeDrop(path)) == nil else { throw PipeFailure.invalid }
    }
    let request = Request(op: .ask, q: "示例\n第二行")
    let data = try request.encoded()
    let record = try JSONSerialization.jsonObject(with: data) as? [String: String]
    guard data.filter({ $0 == 0x0a }).count == 1, record == ["op":"ask", "q":"示例\n第二行"] else { throw PipeFailure.invalid }
    let fake = Pipe()
    try fake.fileHandleForWriting.write(contentsOf: Data(#"{"ok":true,"answer":"内容[1]","sources":[{"title":"标题","path":"a.md","line":2,"kind":"原文","snippet":"内容"}],"canSave":true}"#.utf8) + Data([10]))
    let result = try Backend.read(fake.fileHandleForReading)
    guard result.ok, result.canSave == true, result.sources?.first?.line == 2 else { throw PipeFailure.invalid }
    // Exercise page-scoped mode changes without a live bridge or vault.
    let fixture = #"{"ok":true,"answer":"原始回答","sections":[{"title":"","body":"首段 [1]"},{"title":"证据","body":"引文 [2]"}],"canSave":true,"canFollow":true}"#
    let revised = try JSONDecoder().decode(Reply.self, from: Data(fixture.utf8))
    guard result.copyText == "内容[1]", result.parts.count == 1, result.canFollow == nil,
          revised.parts.count == 2, revised.copyText == "首段 [1]\n\n证据\n引文 [2]" else { throw PipeFailure.invalid }
    let sample = Store()
    sample.present(revised, for: .ask, heading: "原始问题")
    sample.question = "原始问题"
    guard sample.mayFollow, !sample.following, !sample.sourcesExpanded,
          sample.prepare(.ask).followup == nil else { throw PipeFailure.invalid }
    sample.toggleFollow()
    guard sample.following, sample.question.isEmpty else { throw PipeFailure.invalid }
    sample.toggleFollow()
    guard !sample.following, sample.question == "原始问题" else { throw PipeFailure.invalid }
    sample.toggleFollow()
    sample.question = "为什么"
    let continuation = try JSONSerialization.jsonObject(with: sample.prepare(.ask).encoded()) as? [String:Any]
    guard continuation?["followup"] as? Bool == true, continuation?["q"] as? String == "为什么",
          !sample.following, sample.prepare(.ask).followup == nil else { throw PipeFailure.invalid }
    sample.present(revised, for: .ask, heading: "为什么")
    sample.present(Reply(ok: true), for: .save, heading: "")
    guard sample.mayFollow, sample.result?.canSave == false, sample.title == "为什么" else { throw PipeFailure.invalid }
    sample.toggleFollow()
    guard sample.prepare(.search).followup == nil, !sample.following else { throw PipeFailure.invalid }
    for op in [Op.search, Op.recent] {
        sample.present(revised, for: op, heading: "最近")
        guard sample.sourcesExpanded, !sample.mayFollow else { throw PipeFailure.invalid }
    }
    sample.present(result, for: .ask, heading: "旧格式")
    guard !sample.sourcesExpanded, !sample.mayFollow else { throw PipeFailure.invalid }
    sample.present(Reply(ok: true, answer: "请查看原文"), for: .ask, heading: "未取得引文")
    guard sample.sourcesExpanded else { throw PipeFailure.invalid }
    print("JSONL, links, drops, sections, source disclosure and one-turn follow-up passed")
}

@main
private enum Program {
    @MainActor static func main() {
        signal(SIGPIPE, SIG_IGN)
        if CommandLine.arguments.dropFirst().first == "--self-test" {
            do { try selfTest() } catch { print("Offline checks failed"); exit(1) }
            return
        }
        if CommandLine.arguments.dropFirst().first == "--live-check" {
            do { try Backend.shared.liveCheck() } catch { print("Bridge self-check failed"); exit(1) }
            return
        }
        NotesApp.main()
    }
}
