import CryptoKit
import Foundation

// Checks a downloaded model file against the digest Hugging Face publishes for
// the same revision, so a corrupted or substituted body is refused instead of
// handed to onnxruntime or mlx.
//
// Why this exists: the only guard before it was Content-Length. That catches a
// truncated transfer, which is the common failure, and nothing else. A file of
// the right length with the wrong bytes was accepted, cached, and loaded
// forever after — the size>0 "already downloaded" check means it is never
// fetched again. Weights are executable input to two C/C++ runtimes, and the
// largest of them are several GB from a CDN.
//
// The listing endpoint is the independent statement of what each file should
// contain. Two forms appear there:
//
//   lfs.oid    SHA-256 of the bytes, for anything stored in Git LFS (weights)
//   oid        the git blob id — SHA-1 over "blob <size>\0" + the bytes
//
// Both are checked with the same streaming pass, so a 4.5 GB file is never
// held in memory a second time.
//
// What this does NOT do: pin a digest in the source tree. The expectation is
// whatever Hugging Face says at download time, over TLS. That detects
// corruption and a CDN serving the wrong object; it does not defend against a
// compromised upstream account. Pinning `immich-app` zoo digests in the tree
// would be the next step, and is deliberately not pretended here.
//
// Asking the API is best effort. A machine that cannot reach it still gets its
// models, with one warning per repository, because a listing endpoint having a
// bad afternoon must not stop a library from being processed.
enum ModelIntegrity {
    enum Expectation {
        case sha256(String)
        case gitBlobSha1(String, size: Int)
    }

    private static let lock = NSLock()
    nonisolated(unsafe) private static var manifests: [String: [String: Expectation]] = [:]
    nonisolated(unsafe) private static var unavailableUntil: [String: Date] = [:]
    nonisolated(unsafe) private static var announced: Set<String> = []

    /// How long an unreachable listing is left alone before it is asked again.
    /// Long enough that a burst of downloads does not hammer the API, short
    /// enough that one 429 does not switch checking off for days of uptime.
    private static let retryAfter: TimeInterval = 600

    /// nil when the file matches, or when there is nothing to compare it to.
    /// Otherwise a sentence explaining what is wrong with it.
    static func mismatch(fileAt url: URL, path: String, repo: String) -> String? {
        guard let why = check(fileAt: url, path: path, table: manifest(repo: repo)) else {
            return nil
        }
        // The cached listing can predate an upstream update to this file, and
        // a good download checked against a stale digest would be deleted on
        // every retry until the service restarts. Ask once more before
        // condemning it; if the listing cannot be read now, keep the verdict.
        guard let fresh = manifest(repo: repo, refresh: true) else { return why }
        return check(fileAt: url, path: path, table: fresh)
    }

    private static func check(fileAt url: URL, path: String,
                              table: [String: Expectation]?) -> String? {
        guard let table, let expected = table[path] else { return nil }
        let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) ?? 0
        if size == 0 {
            return "\(path) is empty"
        }
        let algorithm: String
        let want: String
        switch expected {
        case .sha256(let hex):
            algorithm = "SHA-256"
            want = hex
        case .gitBlobSha1(let hex, let expectedSize):
            algorithm = "SHA-1"
            want = hex
            if size != expectedSize {
                return "\(path) is \(size) bytes, expected \(expectedSize)"
            }
        }
        guard let got = digest(fileAt: url, gitBlob: algorithm == "SHA-1") else {
            // A read error says nothing about the bytes, and a mismatch makes
            // the caller delete what may be a good multi-GB download.
            print("[native-ml] could not read \(path) back to check it; keeping it unchecked")
            return nil
        }
        if got != want {
            return "\(path) failed its \(algorithm) check "
                + "(got \(got.prefix(12))…, expected \(want.prefix(12))…)"
        }
        return nil
    }

    // MARK: - Manifest

    /// path -> expectation for one repository, or nil when the API could not be
    /// asked. Cached for the life of the process, since a model is fetched
    /// once; *refresh* asks again regardless. A failed listing is retried after
    /// `retryAfter` rather than remembered for good.
    private static func manifest(repo: String, refresh: Bool = false) -> [String: Expectation]? {
        lock.lock()
        if !refresh {
            if let known = manifests[repo] {
                lock.unlock()
                return known
            }
            if let until = unavailableUntil[repo], until > Date() {
                lock.unlock()
                return nil
            }
        }
        lock.unlock()

        let fetched = fetchManifest(repo: repo)

        lock.lock()
        if let fetched {
            manifests[repo] = fetched
            unavailableUntil[repo] = nil
            if announced.insert(repo).inserted {
                print("[native-ml] \(repo): \(fetched.count) files carry a published digest")
            }
        } else {
            unavailableUntil[repo] = Date().addingTimeInterval(retryAfter)
            if announced.insert(repo).inserted {
                print("[native-ml] \(repo): could not read Hugging Face's file listing; "
                    + "downloads are checked for length only until it answers")
            }
        }
        lock.unlock()
        return fetched
    }

    /// Every page of the recursive tree listing. The API pages at about a
    /// thousand entries and names the next page in a `Link: <...>; rel="next"`
    /// header; a repository past the first page would otherwise have its later
    /// files silently unchecked. Any page failing fails the whole listing, so a
    /// partial table is never mistaken for the full one.
    private static func fetchManifest(repo: String) -> [String: Expectation]? {
        var next = URL(string: "https://huggingface.co/api/models/\(repo)/tree/main?recursive=true")
        var out: [String: Expectation] = [:]
        var pages = 0
        while let url = next {
            pages += 1
            guard pages <= 50, let (rows, link) = fetchPage(url) else { return nil }
            for row in rows {
                guard let path = row["path"] as? String else { continue }
                if let lfs = row["lfs"] as? [String: Any], let oid = lfs["oid"] as? String {
                    out[path] = .sha256(oid.lowercased())
                } else if let oid = row["oid"] as? String,
                          let size = (row["size"] as? NSNumber)?.intValue {
                    out[path] = .gitBlobSha1(oid.lowercased(), size: size)
                }
            }
            next = link.flatMap(nextPage)
        }
        return out.isEmpty ? nil : out
    }

    private static func fetchPage(_ url: URL) -> ([[String: Any]], String?)? {
        var req = URLRequest(url: url)
        req.timeoutInterval = 30
        // Same additive token SigLIPNative uses: raises the rate limit, and is
        // needed at all for a gated repository.
        if let token = ProcessInfo.processInfo.environment["HF_TOKEN"], !token.isEmpty {
            req.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        let sem = DispatchSemaphore(value: 0)
        var payload: Data?
        var response: HTTPURLResponse?
        URLSession(configuration: .ephemeral).dataTask(with: req) { data, resp, _ in
            payload = data
            response = resp as? HTTPURLResponse
            sem.signal()
        }.resume()
        sem.wait()

        guard let response, response.statusCode == 200, let data = payload,
              let rows = (try? JSONSerialization.jsonObject(with: data)) as? [[String: Any]]
        else { return nil }
        return (rows, response.value(forHTTPHeaderField: "Link"))
    }

    /// The `rel="next"` target of a Link header, or nil on the last page.
    static func nextPage(_ link: String) -> URL? {
        for part in link.split(separator: ",") {
            let fields = part.split(separator: ";").map {
                $0.trimmingCharacters(in: .whitespaces)
            }
            guard fields.count >= 2, fields.dropFirst().contains(where: {
                $0.replacingOccurrences(of: " ", with: "") == "rel=\"next\""
            }) else { continue }
            let target = fields[0]
            guard target.hasPrefix("<"), target.hasSuffix(">") else { continue }
            return URL(string: String(target.dropFirst().dropLast()))
        }
        return nil
    }

    // MARK: - Hashing

    /// 64 lowercase hex characters, or nil when the file cannot be read.
    /// *gitBlob* hashes the git object id instead of the raw bytes.
    private static func digest(fileAt url: URL, gitBlob: Bool) -> String? {
        guard let handle = try? FileHandle(forReadingFrom: url) else { return nil }
        defer { try? handle.close() }

        if gitBlob {
            guard let size = (try? url.resourceValues(forKeys: [.fileSizeKey]).fileSize) else {
                return nil
            }
            var sha1 = Insecure.SHA1()
            sha1.update(data: Data("blob \(size)\0".utf8))
            guard readAll(handle, { sha1.update(data: $0) }) else { return nil }
            return sha1.finalize().map { String(format: "%02x", $0) }.joined()
        }
        var sha256 = SHA256()
        guard readAll(handle, { sha256.update(data: $0) }) else { return nil }
        return sha256.finalize().map { String(format: "%02x", $0) }.joined()
    }

    /// Feeds every 4 MiB chunk to *body*. False when the file stopped reading
    /// early, so a half-read file is never reported as a mismatch (which would
    /// delete a good download over a transient I/O error).
    private static func readAll(_ handle: FileHandle, _ body: (Data) -> Void) -> Bool {
        while true {
            let chunk: Data?
            do {
                chunk = try handle.read(upToCount: 4 << 20)
            } catch {
                return false
            }
            guard let chunk, !chunk.isEmpty else { return true }
            body(chunk)
        }
    }
}
