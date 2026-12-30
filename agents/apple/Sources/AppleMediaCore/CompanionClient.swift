import Foundation

/// Private outbound agent connection. No listener, browser token, BlackBox credential or media staging.
public struct CompanionClient: Equatable {
    public let base: URL
    private let token: String
    public init(configuration: URL) throws {
        let data=try Data(contentsOf:configuration)
        guard let object=try JSONSerialization.jsonObject(with:data) as? [String:String],
              let endpoint=object["url"], let url=URL(string:endpoint), let token=object["token"],token.count>=32,
              url.user == nil, url.password == nil, url.query == nil,
              url.scheme == "https" || (url.scheme == "http" && ["127.0.0.1","localhost","::1"].contains(url.host ?? "")) else {throw ClientError.configuration}
        self.base=url;self.token=token
    }
    public enum ClientError:Error {case configuration, response(Int), oversized}
    // Bound the connection pool to the common control-plane deadlines.
    // Variable sampling deadlines retain a dedicated session.
    private static func makeSession(_ seconds:TimeInterval) -> URLSession {
        let config=URLSessionConfiguration.ephemeral
        config.urlCache=nil;config.httpCookieStorage=nil;config.requestCachePolicy = .reloadIgnoringLocalCacheData
        config.timeoutIntervalForRequest=seconds;config.timeoutIntervalForResource=seconds
        config.httpMaximumConnectionsPerHost=4
        return URLSession(configuration:config,delegate:NoRedirect(),delegateQueue:nil)
    }
    private static let controlSessions:[TimeInterval:URLSession] =
        Dictionary(uniqueKeysWithValues:[5.0,8.0,15.0,25.0,45.0].map {($0,makeSession($0))})

    /// Read only the bounded representation associated with this agent's lease.
    public func sharedPreview(_ key:String) async throws -> Data {
        guard key.count==48,key.allSatisfy({"0123456789abcdef".contains($0)}) else {throw ClientError.configuration}
        var request=URLRequest(url:base.appendingPathComponent("api/media/agent/shared-previews/"+key+"/video"))
        request.setValue("Bearer "+token,forHTTPHeaderField:"Authorization")
        let session=Self.makeSession(25)
        defer {session.invalidateAndCancel()}
        let (bytes,response)=try await session.bytes(for:request)
        guard let http=response as? HTTPURLResponse,http.statusCode==200,
              http.mimeType=="video/mp4",response.expectedContentLength>0,
              response.expectedContentLength<=2*1024*1024 else {
            throw ClientError.response((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        var data=Data();data.reserveCapacity(Int(response.expectedContentLength))
        for try await byte in bytes {
            guard data.count<2*1024*1024 else {throw ClientError.oversized}
            data.append(byte)
        }
        guard data.count==Int(response.expectedContentLength),data.count>=8,
              data[4..<8]==Data("ftyp".utf8) else {throw ClientError.configuration}
        return data
    }

    /// Binary render-source transport; the bridge retains lease and offset authority.
    public func sourceOffset(_ path:String) async throws -> Int {
        let reply=try await sourceRequest(path+"/offset",method:"GET",offset:nil,data:nil,timeout:5)
        guard let offset=reply["offset"] as? Int,offset>=0 else {throw ClientError.configuration}
        return offset
    }

    public func uploadSourceChunk(_ path:String,offset:Int,data:Data) async throws -> Int {
        guard offset>=0,!data.isEmpty,data.count<=2*1024*1024 else {throw ClientError.oversized}
        let reply=try await sourceRequest(path+"/chunk",method:"PATCH",offset:offset,data:data,timeout:15)
        guard let received=reply["offset"] as? Int,received>=0 else {throw ClientError.configuration}
        return received
    }

    private func sourceRequest(_ path:String,method:String,offset:Int?,data:Data?,timeout:TimeInterval) async throws -> [String:Any] {
        var request=URLRequest(url:base.appendingPathComponent(path))
        request.httpMethod=method;request.timeoutInterval=timeout
        request.setValue("Bearer "+token,forHTTPHeaderField:"Authorization")
        if let offset,let data {
            request.setValue("application/octet-stream",forHTTPHeaderField:"Content-Type")
            request.setValue(String(offset),forHTTPHeaderField:"Upload-Offset")
            request.httpBody=data
        }
        let pooled=Self.controlSessions[timeout]
        let session=pooled ?? Self.makeSession(timeout)
        defer {if pooled == nil {session.finishTasksAndInvalidate()}}
        let (result,response)=try await session.data(for:request)
        guard let http=response as? HTTPURLResponse,(200..<300).contains(http.statusCode) else {
            throw ClientError.response((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        guard result.count<=1_000_000 else {throw ClientError.oversized}
        return try JSONSerialization.jsonObject(with:result) as? [String:Any] ?? [:]
    }

    public func post(_ path:String, _ body:[String:Any]=[:], timeout:TimeInterval?=nil) async throws -> [String:Any] {
        var request=URLRequest(url:base.appendingPathComponent(path))
        request.httpMethod="POST";request.timeoutInterval=timeout ?? 45
        request.setValue("Bearer "+token,forHTTPHeaderField:"Authorization")
        request.setValue("application/json",forHTTPHeaderField:"Content-Type")
        let data=try JSONSerialization.data(withJSONObject:body)
        guard data.count<=4_100_000 else {throw ClientError.oversized}
        request.httpBody=data
        let seconds=timeout ?? 45
        let pooled=Self.controlSessions[seconds]
        let session=pooled ?? Self.makeSession(seconds)
        defer {if pooled == nil {session.finishTasksAndInvalidate()}}
        let (result,response)=try await session.data(for:request)
        guard let http=response as? HTTPURLResponse,(200..<300).contains(http.statusCode) else {
            throw ClientError.response((response as? HTTPURLResponse)?.statusCode ?? 0)
        }
        guard result.count<=1_000_000 else {throw ClientError.oversized}
        return try JSONSerialization.jsonObject(with:result) as? [String:Any] ?? [:]
    }
}
private final class NoRedirect:NSObject,URLSessionTaskDelegate {
    func urlSession(_ session:URLSession,task:URLSessionTask,willPerformHTTPRedirection response:HTTPURLResponse,newRequest request:URLRequest,completionHandler:@escaping(URLRequest?)->Void) {completionHandler(nil)}
}

/// Recovery policy shared by the native worker and deterministic fault tests.
public enum SourceChunkRecovery {
    public enum Failure: Error { case unexpectedOffset }
    @MainActor public static func upload(offset:Int, bytes:Data,
        validate:() throws -> Void, active:() async throws -> Void,
        send:(Int,Data) async throws -> Int, query:() async throws -> Int,
        delay:(UInt64) async throws -> Void = {try await Task.sleep(nanoseconds:$0)}
    ) async throws -> Int {
        let expected=offset+bytes.count
        for attempt in 0..<3 {
            try Task.checkCancellation()
            try validate()
            do {
                let received=try await send(offset,bytes)
                guard received==expected else {throw Failure.unexpectedOffset}
                return received
            } catch {
                let transient:Bool
                if let network=error as? URLError {
                    transient=[.timedOut,.networkConnectionLost,.cannotConnectToHost,.notConnectedToInternet].contains(network.code)
                } else if let response=error as? CompanionClient.ClientError,case .response(let status)=response {
                    transient=[409,502,503,504].contains(status)
                } else {transient=false}
                guard transient else {throw error}
                try Task.checkCancellation()
                try await active()
                let received=try await query()
                if received==expected {return received}
                guard received==offset,attempt<2 else {throw error}
                try await delay(UInt64(attempt+1)*200_000_000)
            }
        }
        throw Failure.unexpectedOffset
    }
}

/// Replaying the identical terminal receipt cannot authorize a media operation.
public enum TerminalReceiptRecovery {
    public static func ambiguous(_ error:Error) -> Bool {
        if let e=error as? URLError {
            return [.timedOut,.networkConnectionLost,.cannotConnectToHost,.notConnectedToInternet].contains(e.code)
        }
        if let e=error as? CompanionClient.ClientError {
            if case .response(let status)=e {return [502,503,504].contains(status)}
            return false
        }
        // A response that cannot be decoded may still have committed.
        return error is DecodingError || (error as NSError).domain==NSCocoaErrorDomain
    }
    public static func send(
        operation:() async throws -> [String:Any],
        delay:(UInt64) async throws -> Void = {try await Task.sleep(nanoseconds:$0)},
        retry:() -> Void = {}
    ) async throws -> [String:Any] {
        for attempt in 0..<3 {
            try Task.checkCancellation()
            do {return try await operation()}
            catch {
                guard attempt<2,ambiguous(error) else {throw error}
                retry()
                try await delay(UInt64(attempt+1)*200_000_000)
            }
        }
        throw CompanionClient.ClientError.configuration
    }
}
