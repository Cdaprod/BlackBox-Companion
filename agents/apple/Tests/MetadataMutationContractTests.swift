import Foundation

final class FakeProvider: MetadataMutationProvider {
    var value: MutationSnapshot, reads = 0, writes = 0
    var beforeApply: () -> Void = {}, afterApply: () -> Void = {}
    var failRead = false, failApply = false, corrupt = false
    init(_ value: MutationSnapshot) { self.value = value }
    func read(localIdentifier: String) throws -> MutationSnapshot {
        reads += 1; if failRead { throw MutationContractError.unsupported }; return value
    }
    func apply(_ plan: MutationPlan, stillAllowed: @escaping () -> Bool) throws {
        beforeApply()
        guard stillAllowed(), value.matches(plan.baseline) else { throw MutationContractError.conflict }
        writes += 1
        value = MutationSnapshot(revision:"r2",caption:plan.captionAddition ?? value.caption,keywords:corrupt ? [] : value.keywords+plan.keywordAdditions)
        afterApply(); if failApply { throw MutationContractError.unsupported }
    }
}
@main struct Tests {
    static func main() throws {
        let h = String(repeating:"a",count:64), id = String(repeating:"b",count:32)
        var raw: [String:Any] = ["grant_id":id,"approval_record_id":String(repeating:"c",count:32),"local_identifier":"local/one","source_revision":"r1","baseline":["caption":NSNull(),"keywords":["Workshop","WORKSHOP"]],"additions":["caption":"New caption","keywords":["fabrication"]],"deadline_seconds":60,"network_allowed":false,"confirmed":true]
        for key in ["intent_id","comparison_id","proposal_id","evidence_snapshot_id","native_observation_id","native_metadata_fingerprint","asset_id"] { raw[key]=h }
        let plan=try MutationPlan.parse(raw)
        func reject(_ key:String,_ value:Any) { var b=raw;b[key]=value;do{_ = try MutationPlan.parse(b);fatalError("accepted invalid plan")}catch{} }
        reject("confirmed",1);reject("network_allowed",true);reject("deadline_seconds",61);reject("grant_id","bad");reject("extra",true)
        reject("baseline",["caption":"Existing","keywords":["Workshop"]]);reject("additions",["caption":NSNull(),"keywords":[" workshop "]]);reject("additions",["caption":NSNull(),"keywords":[]]);reject("additions",["caption":"", "keywords":["a"]]);reject("additions",["caption":NSNull(),"keywords":["ＦＡＢＲＩＣＡＴＩＯＮ","fabrication"]]);reject("baseline",["caption":NSNull(),"keywords":Array(0..<64).map{ "k\($0)" }]);reject("baseline",["caption":NSNull()])
        let provider=FakeProvider(plan.baseline), exec=MetadataMutationExecutor()
        precondition(exec.execute(plan,provider:provider).outcome == .denied && provider.reads == 0)
        precondition(exec.execute(plan,provider:provider,executionEnabled:true,exclusiveWorker:true).outcome == .denied && provider.reads == 0)
        precondition(exec.execute(plan,provider:provider,executionEnabled:true,authorized:{_ in true}).outcome == .denied)
        var time=10.0, cancel=false
        func run(_ e:MetadataMutationExecutor,_ p:FakeProvider)->MutationReceipt { e.execute(plan,provider:p,executionEnabled:true,exclusiveWorker:true,authorized:{$0==plan.binding},cancelled:{cancel},now:{time}) }
        let conflict=FakeProvider(MutationSnapshot(revision:"r1",caption:"Existing",keywords:["Workshop","WORKSHOP"]))
        precondition(run(exec,conflict).outcome == .conflictBeforeSubmission && conflict.writes == 0)
        let changed=FakeProvider(MutationSnapshot(revision:"r9",caption:nil,keywords:["Workshop","WORKSHOP"]))
        precondition(run(exec,changed).outcome == .conflictBeforeSubmission)
        cancel=true;precondition(run(exec,provider).outcome == .cancelledBeforeSubmission);cancel=false
        let result=run(exec,provider);precondition(result.outcome == .verified && result.revisionAfter == "r2" && provider.writes == 1 && provider.reads == 2)
        precondition(run(exec,provider).outcome == .replay && provider.writes == 1)
        let race=FakeProvider(plan.baseline);race.beforeApply={race.value=MutationSnapshot(revision:"r1",caption:"Changed",keywords:[])}
        precondition(run(MetadataMutationExecutor(),race).outcome == .submittedUnverified && race.writes == 0)
        let late=FakeProvider(plan.baseline);late.afterApply={time=30}
        precondition(run(MetadataMutationExecutor(),late).outcome == .submittedUnverified && late.writes == 1 && late.reads == 1);time=10
        let uncertain=FakeProvider(plan.baseline);uncertain.failApply=true
        precondition(run(MetadataMutationExecutor(),uncertain).outcome == .submittedUnverified && uncertain.writes == 1)
        let mismatch=FakeProvider(plan.baseline);mismatch.corrupt=true
        precondition(run(MetadataMutationExecutor(),mismatch).outcome == .submittedUnverified)
        let unsupported=FakeProvider(plan.baseline);unsupported.failRead=true
        precondition(run(MetadataMutationExecutor(),unsupported).outcome == .unavailableBeforeSubmission && unsupported.writes == 0)
        let stopping=FakeProvider(plan.baseline);stopping.beforeApply={cancel=true}
        precondition(run(MetadataMutationExecutor(),stopping).outcome == .submittedUnverified && stopping.writes == 0);cancel=false
        let busy=MetadataMutationExecutor(), nested=FakeProvider(plan.baseline);nested.beforeApply={precondition(run(busy,nested).outcome == .busy)}
        precondition(run(busy,nested).outcome == .verified)
        // Keyword-only changes preserve the exact existing caption; native order is irrelevant.
        raw["baseline"]=["caption":"Existing", "keywords":["Workshop","WORKSHOP"]];raw["additions"]=["caption":NSNull(),"keywords":["fabrication"]]
        let words=try MutationPlan.parse(raw)
        precondition(words.verifies(MutationSnapshot(revision:"r2",caption:"Existing",keywords:["fabrication","WORKSHOP","Workshop"])))
        precondition(!words.verifies(MutationSnapshot(revision:"r2",caption:"Changed",keywords:["fabrication","WORKSHOP","Workshop"])))
        precondition(!words.verifies(MutationSnapshot(revision:"r2",caption:"Existing",keywords:["fabrication","Workshop"])))
        print("Mutation plan, separate grant gate, preservation, conflict, cancellation, replay, serialization and verification checks passed")
    }
}
