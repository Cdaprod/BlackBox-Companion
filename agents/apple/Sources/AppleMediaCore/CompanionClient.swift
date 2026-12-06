import Foundation

/// Private outbound agent connection. No listener, browser token, BlackBox credential or media staging.
public struct CompanionClient {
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
    public func post(_ path:String, _ body:[String:Any]=[:], timeout:TimeInterval?=nil) async throws -> [String:Any] {
        var request=URLRequest(url:base.appendingPathComponent(path))
        request.httpMethod="POST";request.timeoutInterval=timeout ?? 45
        request.setValue("Bearer "+token,forHTTPHeaderField:"Authorization")
        request.setValue("application/json",forHTTPHeaderField:"Content-Type")
        let data=try JSONSerialization.data(withJSONObject:body)
        guard data.count<=4_100_000 else {throw ClientError.oversized}
        request.httpBody=data
        let config=URLSessionConfiguration.ephemeral
        config.urlCache=nil;config.httpCookieStorage=nil;config.requestCachePolicy = .reloadIgnoringLocalCacheData
        if let timeout {config.timeoutIntervalForRequest=timeout;config.timeoutIntervalForResource=timeout}
        let session=URLSession(configuration:config,delegate:NoRedirect(),delegateQueue:nil)
        defer {session.finishTasksAndInvalidate()}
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
