import Foundation
import AVFoundation
import AppleMediaCore

/// Observes the existing player. AVPlayer playing is readiness evidence, not a presented frame.
@MainActor final class NativePlaybackQoE {
    let session=UUID().uuidString.replacingOccurrences(of:"-",with:"").lowercased()
    private let asset:String
    private let client:CompanionClient
    private let began:Double
    private var sequence=0
    private var events=[[String:Any]]()
    private var observations=[NSKeyValueObservation]()
    private var tokens=[NSObjectProtocol]()
    private var started=false
    private var frameReady=false
    private var output:AVPlayerItemVideoOutput?
    private var outputItem:AVPlayerItem?
    private weak var observedPlayer:AVPlayer?
    private var frameObserver:Any?
    private var finished=false
    init(asset:String, client:CompanionClient, began:Double) {
        self.asset=asset;self.client=client;self.began=began
        state("REQUESTED");state("CACHE_LOOKUP")
        // Persist intent before playback completes; a process exit can otherwise hide abandonment.
        let initial=events;events.removeAll()
        Task { _=try? await client.post("api/media/agent/qoe",["events":initial],timeout:3) }
    }
    private static var build:String {
        let revision=Bundle.main.object(forInfoDictionaryKey:"CompanionSourceRevision") as? String ?? ""
        return revision.range(of:"^[0-9a-f]{7,64}$",options:.regularExpression) != nil ? revision : "unknown"
    }
    private func emit(_ kind:String,_ fields:[String:Any]=[:]) {
        guard events.count<256 else{return}
        var e:[String:Any]=["schema_version":1,"session_id":session,"trace_id":session,
            "span_id":String(session.prefix(16)),"sequence":sequence,"platform":"native",
            "asset_id":asset,"profile":"standard","kind":kind,"clock_domain":"native",
            "build":Self.build,
            "monotonic_ms":ProcessInfo.processInfo.systemUptime*1000]
        for (k,v) in fields {e[k]=v}
        events.append(e);sequence+=1
    }
    private func state(_ s:String){emit("state",["state":s])}
    func bind(_ player:AVPlayer) {
        state("DECODING")
        observations.append(player.observe(\.timeControlStatus,options:[.new]) { [weak self] player,_ in
            let status=player.timeControlStatus
            Task { @MainActor [weak self] in
                guard let self,!self.finished else{return}
                switch status {
                case .playing:
                    self.state("PLAYING")
                    self.started=true
                case .waitingToPlayAtSpecifiedRate:
                    if self.started {self.state("BUFFERING")}
                case .paused:
                    if self.started {self.state("PAUSED")}
                @unknown default: break
                }
            }
        })
        tokens.append(NotificationCenter.default.addObserver(forName:Notification.Name("BlackBoxPlayerReadyForDisplay"),object:player,queue:.main) { [weak self] _ in
            Task { @MainActor in
                guard let self,!self.finished,!self.frameReady else{return}
                self.frameReady=true
                self.emit("first_frame",["elapsed_ms":min(600000,ProcessInfo.processInfo.systemUptime*1000-self.began),
                                        "measurement":"ready"])
            }
        })
        if let item=player.currentItem {
            // A pixel buffer proves decoding, not presentation by the view.
            let output=AVPlayerItemVideoOutput(pixelBufferAttributes:nil)
            item.add(output);self.output=output;outputItem=item;observedPlayer=player
            frameObserver=player.addPeriodicTimeObserver(forInterval:CMTime(value:1,timescale:30),queue:.main) { [weak self] time in
                Task { @MainActor [weak self] in
                    guard let self,!self.finished,let output=self.output,
                          output.hasNewPixelBuffer(forItemTime:time),
                          output.copyPixelBuffer(forItemTime:time,itemTimeForDisplay:nil) != nil else{return}
                    self.emit("first_frame",["elapsed_ms":min(600000,ProcessInfo.processInfo.systemUptime*1000-self.began),
                                             "measurement":"decoded"])
                    self.releaseOutput()
                }
            }
            tokens.append(NotificationCenter.default.addObserver(forName:.AVPlayerItemNewAccessLogEntry,object:item,queue:.main) { [weak self] _ in
                Task { @MainActor in
                    guard let self,!self.finished,let log=item.accessLog() else{return}
                    let bytes=log.events.map(\.numberOfBytesTransferred).filter {$0>=0}.reduce(0,+)
                    if bytes>0 {self.emit("transfer",["bytes":bytes])}
                }
            })
            tokens.append(NotificationCenter.default.addObserver(forName:.AVPlayerItemDidPlayToEndTime,object:item,queue:.main) { [weak self] _ in
                Task { @MainActor in self?.finish("success") }
            })
            tokens.append(NotificationCenter.default.addObserver(forName:.AVPlayerItemFailedToPlayToEndTime,object:item,queue:.main) { [weak self] _ in
                Task { @MainActor in self?.finish("failure") }
            })
        }
    }
    private func releaseOutput() {
        if let token=frameObserver {observedPlayer?.removeTimeObserver(token);frameObserver=nil}
        if let output {outputItem?.remove(output)}
        output=nil;outputItem=nil;observedPlayer=nil
    }
    func fail(_ reason:String?) {
        let disk=["filesystem_reserve","temporary_budget"].contains(reason ?? "")
        let denied=disk || ["policy_paused","daily_budget","hourly_limit","concurrency_limit",
                             "source_size_limit","source_or_scope_denied"].contains(reason ?? "")
        let error=disk ? "disk_budget" : reason=="source_size_limit" ? "source_budget" :
            denied ? "admission_denied" : reason=="encoder_timeout" ? "timeout" :
            (reason?.hasPrefix("encoder_") == true ? "encoder" : "source_unavailable")
        finish(denied ? "denied" : "failure",error:error)
    }
    func finish(_ outcome:String,error:String="none") {
        guard !finished else{return};finished=true
        state(outcome=="success" ? "ENDED" : outcome=="failure" ? "FAILED" : "CANCELLED")
        emit("terminal",["outcome":outcome,"error":error != "none" ? error : (outcome=="failure" ? "decoder" : "none")])
        releaseOutput()
        observations.removeAll()
        for t in tokens {NotificationCenter.default.removeObserver(t)};tokens.removeAll()
        let batch=events;events.removeAll();let client=self.client
        Task { _=try? await client.post("api/media/agent/qoe",["events":batch],timeout:3) }
    }
}
