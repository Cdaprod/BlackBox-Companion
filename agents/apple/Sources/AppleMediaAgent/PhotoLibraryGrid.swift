import AppKit
import SwiftUI
import Photos
import AppleMediaCore

/// A virtual PhotoKit grid: the data source is a lazy PHFetchResult, not a
/// materialized array of views, image resources, or semantic records.
struct PhotoLibraryGrid: NSViewRepresentable {
    let snapshot: PHFetchResult<PHAsset>
    var ranked: [PHAsset]? = nil
    let size: CGFloat
    let selected: String
    let onSelect: (Int) -> Void
    let onZoom: (CGFloat) -> Void

    var count: Int { ranked?.count ?? snapshot.count }
    func asset(at index: Int) -> PHAsset { ranked?[index] ?? snapshot.object(at: index) }

    func makeCoordinator() -> Coordinator { Coordinator(parent: self) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        let collection = NSCollectionView()
        let layout = NSCollectionViewFlowLayout()
        layout.minimumInteritemSpacing = 1
        layout.minimumLineSpacing = 1
        layout.itemSize = CGSize(width: size, height: size)
        collection.collectionViewLayout = layout
        collection.backgroundColors = [.clear]
        collection.isSelectable = true
        collection.allowsMultipleSelection = false
        collection.register(PhotoGridItem.self, forItemWithIdentifier: PhotoGridItem.identifier)
        collection.dataSource = context.coordinator
        collection.delegate = context.coordinator
        collection.prefetchDataSource = context.coordinator
        collection.autoresizingMask = [.width]
        scroll.documentView = collection
        context.coordinator.collection = collection
        let pinch = NSMagnificationGestureRecognizer(target: context.coordinator, action: #selector(Coordinator.magnified(_:)))
        collection.addGestureRecognizer(pinch)
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        let c = context.coordinator
        guard let collection = c.collection else { return }
        let changed = c.parent.snapshot !== snapshot || c.parent.ranked?.map(\.localIdentifier) != ranked?.map(\.localIdentifier)
        let resized = c.parent.size != size
        let anchor = collection.indexPathsForVisibleItems().min { $0.item < $1.item }
        c.parent = self
        if changed { c.stopPreheating(); collection.reloadData() }
        if resized, let layout = collection.collectionViewLayout as? NSCollectionViewFlowLayout {
            c.stopPreheating()
            layout.itemSize = CGSize(width: size, height: size)
            layout.invalidateLayout()
            // Retain the same visible asset while changing the layout.
            if let anchor, anchor.item < count {
                collection.scrollToItems(at: [anchor], scrollPosition: .top)
            }
            for index in collection.indexPathsForVisibleItems() where index.item < count {
                if let item = collection.item(at: index) as? PhotoGridItem {
                    item.configure(asset(at: index.item), manager: c.manager, size: c.target)
                }
            }
        }
    }

    static func dismantleNSView(_ nsView: NSScrollView, coordinator: Coordinator) {
        coordinator.stopPreheating()
        coordinator.manager.stopCachingImagesForAllAssets()
        coordinator.collection?.dataSource = nil
        coordinator.collection?.delegate = nil
        coordinator.collection?.prefetchDataSource = nil
    }

    final class Coordinator: NSObject, NSCollectionViewDataSource, NSCollectionViewDelegate, NSCollectionViewPrefetching {
        var parent: PhotoLibraryGrid
        weak var collection: NSCollectionView?
        let manager = PHCachingImageManager()
        private var preheated: [String: PHAsset] = [:]
        private var preheatTarget = CGSize.zero
        private var zoomStart: CGFloat = 0
        init(parent: PhotoLibraryGrid) { self.parent = parent }
        var target: CGSize {
            let edge: CGFloat = parent.size <= 24 ? 32 : parent.size <= 48 ? 64 : parent.size <= 96 ? 128 : 320
            return CGSize(width: edge, height: edge)
        }
        static func options() -> PHImageRequestOptions {
            let config = PHImageRequestOptions()
            config.isNetworkAccessAllowed = false
            config.deliveryMode = .opportunistic
            config.resizeMode = .fast
            return config
        }
        func collectionView(_ collectionView: NSCollectionView, numberOfItemsInSection section: Int) -> Int {
            parent.count
        }
        func collectionView(_ collectionView: NSCollectionView, itemForRepresentedObjectAt indexPath: IndexPath) -> NSCollectionViewItem {
            let item = collectionView.makeItem(withIdentifier: PhotoGridItem.identifier, for: indexPath)
            if let tile = item as? PhotoGridItem, indexPath.item < parent.count {
                tile.configure(parent.asset(at: indexPath.item), manager: manager, size: target)
            }
            return item
        }
        func collectionView(_ collectionView: NSCollectionView, didSelectItemsAt indexPaths: Set<IndexPath>) {
            if let index = indexPaths.first, index.item < parent.count { parent.onSelect(index.item) }
        }
        func collectionView(_ collectionView: NSCollectionView, prefetchItemsAt indexPaths: [IndexPath]) {
            let visible = collectionView.indexPathsForVisibleItems()
            let center = visible.first?.item ?? indexPaths.first?.item ?? 0
            let window = indexPaths.filter { $0.item >= 0 && $0.item < parent.count }
                .sorted { abs($0.item - center) < abs($1.item - center) }.prefix(96)
            let assets = window.map { parent.asset(at: $0.item) }
            let next = Dictionary(assets.map { ($0.localIdentifier, $0) }, uniquingKeysWith: { old, _ in old })
            let removed = preheated.filter { next[$0.key] == nil }.map(\.value)
            let added = next.filter { preheated[$0.key] == nil }.map(\.value)
            if preheatTarget != target { stopPreheating() }
            manager.stopCachingImages(for: removed, targetSize: target, contentMode: .aspectFill, options: Self.options())
            manager.startCachingImages(for: preheated.isEmpty ? assets : added, targetSize: target, contentMode: .aspectFill, options: Self.options())
            preheated = next; preheatTarget = target
        }
        func collectionView(_ collectionView: NSCollectionView, cancelPrefetchingForItemsAt indexPaths: [IndexPath]) {
            let removed = indexPaths.compactMap { index -> PHAsset? in
                guard index.item >= 0, index.item < parent.count else { return nil }
                return preheated.removeValue(forKey: parent.asset(at: index.item).localIdentifier)
            }
            manager.stopCachingImages(for: removed, targetSize: preheatTarget, contentMode: .aspectFill, options: Self.options())
        }
        func stopPreheating() {
            manager.stopCachingImages(for: Array(preheated.values), targetSize: preheatTarget, contentMode: .aspectFill, options: Self.options())
            preheated.removeAll(); preheatTarget = .zero
        }
        @objc func magnified(_ gesture: NSMagnificationGestureRecognizer) {
            if gesture.state == .began { zoomStart = parent.size }
            if gesture.state == .changed {
                parent.onZoom(max(12, min(200, zoomStart * (1 + gesture.magnification))))
            }
        }
    }
}

final class PhotoGridItem: NSCollectionViewItem {
    static let identifier = NSUserInterfaceItemIdentifier("CompanionPhotoTile")
    private let poster = NSImageView()
    private weak var manager: PHCachingImageManager?
    private var request: PHImageRequestID?
    private var generation = UUID()
    private var identity = ""
    private var requestedSize = CGSize.zero
    override func loadView() {
        view = NSView()
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.quaternaryLabelColor.withAlphaComponent(0.2).cgColor
        poster.imageScaling = .scaleProportionallyUpOrDown
        poster.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(poster)
        NSLayoutConstraint.activate([
            poster.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            poster.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            poster.topAnchor.constraint(equalTo: view.topAnchor),
            poster.bottomAnchor.constraint(equalTo: view.bottomAnchor)
        ])
    }
    override var isSelected: Bool {
        didSet { view.layer?.borderWidth = isSelected ? 2 : 0; view.layer?.borderColor = NSColor.controlAccentColor.cgColor }
    }
    override func prepareForReuse() {
        super.prepareForReuse()
        cancel()
        identity = ""
        poster.image = nil
    }
    private func cancel() {
        generation = UUID()
        if let request { manager?.cancelImageRequest(request) }
        request = nil
    }
    func configure(_ asset: PHAsset, manager: PHCachingImageManager, size: CGSize) {
        let next = asset.localIdentifier + AssetDiscovery.revision(asset)
        if next == identity, requestedSize == size, (request != nil || poster.image != nil) {return}
        cancel()
        if next != identity { poster.image = nil }
        requestedSize=size
        identity = next
        self.manager = manager
        let ticket = generation
        request = manager.requestImage(for: asset, targetSize: size, contentMode: .aspectFill, options: PhotoLibraryGrid.Coordinator.options()) { [weak self] image, info in
            DispatchQueue.main.async {
                guard let self, self.generation == ticket, self.identity == next else {return}
                if info?[PHImageCancelledKey] as? Bool == true || info?[PHImageErrorKey] != nil {
                    self.request=nil;return
                }
                guard let image else {
                    if info?[PHImageResultIsDegradedKey] as? Bool != true {self.request=nil}
                    return
                }
                self.poster.image = image
                if info?[PHImageResultIsDegradedKey] as? Bool != true {self.request=nil}
            }
        }
    }
    deinit { if let request { manager?.cancelImageRequest(request) } }
}
