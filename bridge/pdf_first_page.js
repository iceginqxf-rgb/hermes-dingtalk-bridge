// Run by macOS's built-in JavaScript for Automation runtime. PDFKit reads one local page.
ObjC.import('AppKit')
ObjC.import('PDFKit')

function run([source, output, longEdge]) {
    const document = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(source))
    if (document.isNil() || document.isLocked || document.pageCount < 1) throw Error('Unreadable PDF')

    const page = document.pageAtIndex(0)
    const box = $.kPDFDisplayBoxCropBox
    const size = page.boundsForBox(box).size
    const rotated = Math.abs(page.rotation) % 180 === 90
    const width = rotated ? size.height : size.width
    const height = rotated ? size.width : size.height
    if (!(width > 0 && height > 0 && Number.isFinite(width + height))) throw Error('Invalid page size')
    const scale = Number(longEdge) / Math.max(width, height)
    const bounds = $.NSMakeSize(Math.max(1, Math.round(width * scale)), Math.max(1, Math.round(height * scale)))
    const thumbnail = page.thumbnailOfSizeForBox(bounds, box)
    const bitmap = $.NSBitmapImageRep.imageRepWithData(thumbnail.TIFFRepresentation)
    const jpeg = bitmap.representationUsingTypeProperties($.NSBitmapImageFileTypeJPEG, $({NSImageCompressionFactor: 0.86}))
    if (jpeg.isNil() || !jpeg.writeToFileAtomically(output, true)) throw Error('Could not save cover')
}
