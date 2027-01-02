import AppKit
import CryptoKit
import Darwin
import Foundation
import WebKit

// The web document supplies neither bytes nor a path. Only the local wizard can
// request a copy of the retired center's one sealed, non-replaceable archive.
@MainActor
final class TransferBridge: NSObject, WKScriptMessageHandlerWithReply {
    private weak var host: DesktopSystem?
    private let wizard: String

    init(_ host: DesktopSystem, origin: String) {
        self.host = host
        wizard = origin + "/setup/"
    }

    func install(_ controller: WKUserContentController) {
        let script = """
        (() => {
          if (self !== top || location.href !== '\(wizard)') return;
          let busy = false;
          window.addEventListener('click', async event => {
            const button = document.getElementById('download-center');
            if (!button || !button.contains(event.target)) return;
            event.preventDefault();
            event.stopImmediatePropagation();
            if (busy || !event.isTrusted || button.disabled || button.hidden ||
                !button.getClientRects().length || location.href !== '\(wizard)') return;
            busy = true;
            try { await window.webkit.messageHandlers.sccMove.postMessage('save'); }
            finally { busy = false; }
          }, true);
        })();
        """
        controller.addUserScript(WKUserScript(source: script, injectionTime: .atDocumentStart,
                                               forMainFrameOnly: true, in: .defaultClient))
        controller.addScriptMessageHandler(self, contentWorld: .defaultClient, name: "sccMove")
    }

    func userContentController(_ userContentController: WKUserContentController,
                               didReceive message: WKScriptMessage,
                               replyHandler: @escaping (Any?, String?) -> Void) {
        guard let host, let view = message.webView, message.frameInfo.isMainFrame,
              view.url?.absoluteString == wizard, message.frameInfo.request.url?.absoluteString == wizard,
              message.body as? String == "save" else {
            replyHandler(nil, "denied")
            return
        }
        Task { replyHandler(await host.saveTransfer(view), nil) }
    }
}

private func sameEntry(_ a: stat, _ b: stat) -> Bool {
    a.st_dev == b.st_dev && a.st_ino == b.st_ino
}

private func unchanged(_ a: stat, _ b: stat) -> Bool {
    sameEntry(a, b) && a.st_size == b.st_size && a.st_nlink == 1 && b.st_nlink == 1 &&
        a.st_mtimespec.tv_sec == b.st_mtimespec.tv_sec && a.st_mtimespec.tv_nsec == b.st_mtimespec.tv_nsec &&
        a.st_ctimespec.tv_sec == b.st_ctimespec.tv_sec && a.st_ctimespec.tv_nsec == b.st_ctimespec.tv_nsec
}

final class TransferSource {
    private let file: FileHandle
    private let original: stat
    let home: URL

    init(home: URL) throws {
        try DesktopChannel.verifyHome(home)
        self.home = home.resolvingSymlinksInPath()
        let url = self.home.appendingPathComponent("outgoing.sccmove")
        let fd = open(url.path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW)
        guard fd >= 0 else { throw SystemFailure.unavailable }
        file = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        var info = stat()
        guard fstat(fd, &info) == 0, (info.st_mode & S_IFMT) == S_IFREG,
              info.st_uid == getuid(), info.st_mode & 0o077 == 0, info.st_nlink == 1,
              info.st_size > 28, info.st_size <= 256 * 1024 * 1024 else { throw SystemFailure.denied }
        original = info
    }

    func verify() throws {
        var entry = stat()
        guard lstat(home.appendingPathComponent("outgoing.sccmove").path, &entry) == 0,
              unchanged(original, entry) else { throw SystemFailure.changed }
    }

    // Hash the source during copying, then read the staged file back independently.
    func copy(to output: FileHandle) throws -> stat {
        try verify()
        func digest(_ input: FileHandle, copy: Bool) throws -> SHA256.Digest {
            var hash = SHA256()
            var remaining = Int(original.st_size)
            try input.seek(toOffset: 0)
            while remaining > 0 {
                try Task.checkCancellation()
                guard let part = try input.read(upToCount: min(remaining, 256 * 1024)), !part.isEmpty
                else { throw SystemFailure.unavailable }
                if copy { try output.write(contentsOf: part) }
                hash.update(data: part)
                remaining -= part.count
            }
            return hash.finalize()
        }
        let expected = try digest(file, copy: true)
        try output.synchronize()
        var written = stat(), checked = stat()
        guard fstat(output.fileDescriptor, &written) == 0, written.st_size == original.st_size,
              try digest(output, copy: false) == expected,
              fstat(output.fileDescriptor, &checked) == 0, unchanged(written, checked) else {
            throw SystemFailure.changed
        }
        try verify()
        return checked
    }

}

final class TransferDestination {
    private let folder: FileHandle
    private let temp: FileHandle
    private let parent: URL
    private let name: String
    private let scratch = ".scc-" + UUID().uuidString
    private let archive: TransferSource
    private var staged: stat?

    init(_ target: URL, source: TransferSource) throws {
        let path = target.deletingLastPathComponent().standardizedFileURL
        guard target.isFileURL, target.pathExtension.lowercased() == "sccmove",
              !target.lastPathComponent.hasPrefix("."), path.resolvingSymlinksInPath().path == path.path,
              path.path != source.home.path, !path.path.hasPrefix(source.home.path + "/") else {
            throw SystemFailure.denied
        }
        archive = source
        parent = path
        name = target.lastPathComponent
        let dir = open(path.path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC)
        guard dir >= 0 else { throw SystemFailure.unavailable }
        folder = FileHandle(fileDescriptor: dir, closeOnDealloc: true)
        var entry = stat()
        guard fstatat(dir, name, &entry, AT_SYMLINK_NOFOLLOW) != 0, errno == ENOENT else {
            throw SystemFailure.changed
        }
        let fd = openat(dir, scratch, O_CREAT | O_EXCL | O_RDWR | O_CLOEXEC | O_NOFOLLOW, mode_t(0o600))
        guard fd >= 0 else { throw SystemFailure.unavailable }
        temp = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
    }

    deinit {
        var opened = stat(), named = stat()
        if fstat(temp.fileDescriptor, &opened) == 0,
           fstatat(folder.fileDescriptor, scratch, &named, AT_SYMLINK_NOFOLLOW) == 0,
           sameEntry(opened, named) {
            unlinkat(folder.fileDescriptor, scratch, 0)
        }
    }

    func stage(_ source: TransferSource) throws {
        guard source === archive, staged == nil else { throw SystemFailure.changed }
        staged = try archive.copy(to: temp)
    }

    func commit(_ source: TransferSource) throws {
        let dir = folder.fileDescriptor
        var opened = stat(), current = stat(), entry = stat()
        try source.verify()
        guard source === archive, let staged, fstat(dir, &opened) == 0, lstat(parent.path, &current) == 0,
              sameEntry(opened, current), parent.resolvingSymlinksInPath().path == parent.path,
              fstatat(dir, scratch, &entry, AT_SYMLINK_NOFOLLOW) == 0, unchanged(staged, entry),
              renameatx_np(dir, scratch, dir, name, UInt32(RENAME_EXCL)) == 0 else { throw SystemFailure.changed }
        self.staged = nil
    }
}
