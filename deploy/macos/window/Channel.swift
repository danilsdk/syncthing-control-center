import CryptoKit
import Darwin
import Foundation

private enum ConnectionError: Error { case unavailable, rejected }
private func require(_ value: Bool) throws {
    guard value else { throw ConnectionError.rejected }
}

private func bytes(_ text: String, _ count: Int) throws -> Data {
    try require(text.utf8.count == count * 2)
    var result = Data()
    for i in stride(from: 0, to: text.count, by: 2) {
        let start = text.index(text.startIndex, offsetBy: i)
        guard let byte = UInt8(text[start...].prefix(2), radix: 16) else {
            throw ConnectionError.rejected
        }
        result.append(byte)
    }
    try require(hex(result) == text)
    return result
}

private func hex<S: Sequence>(_ data: S) -> String where S.Element == UInt8 {
    data.map { String(format: "%02x", $0) }.joined()
}

private func privateFile(_ path: URL) throws -> Data {
    let fd = open(path.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
    guard fd >= 0 else { throw ConnectionError.unavailable }
    let file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    defer { try? file.close() }
    var info = stat()
    try require(fstat(fd, &info) == 0 && (info.st_mode & S_IFMT) == S_IFREG &&
        info.st_nlink == 1 && info.st_uid == getuid() && info.st_mode & 0o077 == 0 &&
        info.st_size > 0 && info.st_size <= 4096)
    guard let data = try file.read(upToCount: 4097), data.count == info.st_size else {
        throw ConnectionError.rejected
    }
    return data
}

private final class LocalOnly: NSObject, URLSessionTaskDelegate {
    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest,
                    completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }
}

struct DesktopChannel {
    struct Record: Decodable {
        let v: Int
        let profile, generation, key: String
        let port: Int
    }
    private struct Hello: Decodable {
        let v: Int
        let server, proof: String
    }
    private struct Context: Decodable {
        let v: Int
        let generation, profile, stage: String
    }
    private let record: Record
    private let session: URLSession
    private(set) var access = ""
    var generation: String { record.generation }
    var origin: String { "http://127.0.0.1:\(record.port)" }

    static func verifyHome(_ home: URL) throws {
        var info = stat()
        try require(lstat(home.path, &info) == 0 && (info.st_mode & S_IFMT) == S_IFDIR &&
                    info.st_uid == getuid() && info.st_mode & 0o077 == 0)
    }

    private static func read(_ home: URL) throws -> Record {
        try verifyHome(home)
        let identity = try privateFile(home.appendingPathComponent("desktop.id"))
        let data = try privateFile(home.appendingPathComponent("desktop.json"))
        let value = try JSONDecoder().decode(Record.self, from: data)
        try require(value.v == 1 && (1...65535).contains(value.port) &&
                    Data(value.profile.utf8) == identity)
        _ = try bytes(value.profile, 16)
        _ = try bytes(value.generation, 16)
        _ = try bytes(value.key, 32)
        return value
    }

    init(home: URL) throws {
        record = try Self.read(home)
        let config = URLSessionConfiguration.ephemeral
        config.urlCache = nil
        config.httpCookieStorage = nil
        config.httpShouldSetCookies = false
        config.urlCredentialStorage = nil
        config.connectionProxyDictionary = [:]
        config.timeoutIntervalForRequest = 4
        config.timeoutIntervalForResource = 6
        session = URLSession(configuration: config, delegate: LocalOnly(), delegateQueue: nil)
    }

    func close() { session.invalidateAndCancel() }

    func allows(_ url: URL?, navigation: Bool) -> Bool {
        guard let url, url.scheme == "http", url.host == "127.0.0.1", url.port == record.port,
              url.user == nil, url.password == nil else { return false }
        return !navigation || (url.query == nil && ["/", "/setup/", "/setup"].contains(url.path))
    }

    private func send(_ path: String, headers: [String: String], expected: Int) async throws -> Data {
        guard let url = URL(string: origin + "/_desktop/" + path) else { throw ConnectionError.rejected }
        var request = URLRequest(url: url)
        request.httpMethod = path == "context" ? "GET" : "POST"
        request.allHTTPHeaderFields = headers
        let (stream, response) = try await session.bytes(for: request)
        try require(response.url == url && (response as? HTTPURLResponse)?.statusCode == expected)
        var data = Data()
        for try await byte in stream {
            try require(data.count < 4096)
            data.append(byte)
        }
        return data
    }

    mutating func connect() async throws {
        let client = hex((0..<16).map { _ in UInt8.random(in: 0...255) })
        var fields = ["X-SCC-Client": client]
        let reply = try await send("hello", headers: fields, expected: 200)
        let hello = try JSONDecoder().decode(Hello.self, from: reply)
        try require(hello.v == 1)
        _ = try bytes(hello.server, 16)
        let key = SymmetricKey(data: try bytes(record.key, 32))
        let suffix = "\(record.profile)|\(generation)|\(record.port)|\(client)|\(hello.server)"
        func input(_ purpose: String) -> Data { Data("SCC|1|\(purpose)|\(suffix)".utf8) }
        let proof = try bytes(hello.proof, 32)
        try require(HMAC<SHA256>.isValidAuthenticationCode(proof, authenticating: input("server"), using: key))
        fields["X-SCC-Server"] = hello.server
        fields["X-SCC-Proof"] = hex(HMAC<SHA256>.authenticationCode(for: input("client"), using: key))
        _ = try await send("connect", headers: fields, expected: 204)
        access = hex(HMAC<SHA256>.authenticationCode(for: input("window"), using: key))
    }

    func stage(home: URL) async throws -> String {
        let active = try Self.read(home)
        try require(active.profile == record.profile && active.generation == generation &&
                    active.port == record.port && active.key == record.key && !access.isEmpty)
        let reply = try await send("context", headers: ["Cookie": "scc_window=" + access], expected: 200)
        let state = try JSONDecoder().decode(Context.self, from: reply)
        try require(state.v == 1 && state.profile == record.profile && state.generation == generation)
        return state.stage
    }
}
