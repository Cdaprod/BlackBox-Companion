/// Local admission closes during update drain. Remote authority remains a worker check.
public enum RenderAdmissionPolicy {
    public static func canAdmit(photosAuthorized: Bool, updateRequested: Bool, previewLoading: Bool) -> Bool {
        photosAuthorized && !updateRequested && !previewLoading
    }

    public static func canContinue(photosAuthorized: Bool, previewLoading: Bool, requiresLocalReview: Bool, localReviewAvailable: Bool) -> Bool {
        photosAuthorized && !previewLoading && (!requiresLocalReview || localReviewAvailable)
    }
}
