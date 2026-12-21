//! Turns a PDF page or an image file into BGRA pixels, using only what
//! Windows provides: Windows.Data.Pdf for PDFs and Windows.Graphics.Imaging
//! (WIC) for JPEG and PNG.

use std::path::Path;

use windows::Data::Pdf::{PdfDocument, PdfPageRenderOptions};
use windows::Graphics::Imaging::{
    BitmapAlphaMode, BitmapDecoder, BitmapEncoder, BitmapPixelFormat, BitmapTransform, ColorManagementMode,
    ExifOrientationMode,
};
use windows::Storage::Streams::{DataWriter, IRandomAccessStream, InMemoryRandomAccessStream};
use windows::Storage::{FileAccessMode, StorageFile};
use windows::core::{HSTRING, Interface};

/// A 32-bit top-down BGRA bitmap on a white background (alpha flattened).
pub struct Bitmap {
    pub width: u32,
    pub height: u32,
    pub bgra: Vec<u8>,
}

impl Bitmap {
    /// Rotates a quarter turn clockwise (landscape content on portrait paper).
    pub fn rotate_clockwise(&self) -> Bitmap {
        let (w, h) = (self.width as usize, self.height as usize);
        let mut out = vec![0u8; self.bgra.len()];
        for y in 0..h {
            for x in 0..w {
                let src = (y * w + x) * 4;
                // New size is h × w; pixel (x, y) moves to (h - 1 - y, x).
                let dst = (x * h + (h - 1 - y)) * 4;
                out[dst..dst + 4].copy_from_slice(&self.bgra[src..src + 4]);
            }
        }
        Bitmap { width: self.height, height: self.width, bgra: out }
    }

    /// Black and white: every pixel becomes its grey (Rec. 601 luma), so the
    /// page prints in black ink only, whatever the printer's driver does.
    pub fn make_greyscale(&mut self) {
        for px in self.bgra.as_chunks_mut::<4>().0 {
            let (b, g, r) = (px[0] as u32, px[1] as u32, px[2] as u32);
            let grey = ((299 * r + 587 * g + 114 * b + 500) / 1000) as u8;
            px[..3].fill(grey);
        }
    }
}

pub enum Document {
    Pdf(PdfDocument),
    Image(StorageFile),
}

impl Document {
    pub fn open(path: &Path) -> windows::core::Result<Document> {
        let full = std::fs::canonicalize(path).map_err(|_| windows::core::Error::from_thread())?;
        // canonicalize gives a \\?\ path; StorageFile wants a plain one.
        let plain = full.to_string_lossy().trim_start_matches(r"\\?\").to_string();
        let file = StorageFile::GetFileFromPathAsync(&HSTRING::from(plain))?.join()?;
        let ext = path.extension().and_then(|e| e.to_str()).unwrap_or("").to_ascii_lowercase();
        if ext == "pdf" {
            Ok(Document::Pdf(PdfDocument::LoadFromFileAsync(&file)?.join()?))
        } else {
            Ok(Document::Image(file))
        }
    }

    /// A PDF held in memory (the verified print file the app downloaded);
    /// nothing is written to disk.
    pub fn from_pdf_bytes(bytes: &[u8]) -> windows::core::Result<Document> {
        let stream = InMemoryRandomAccessStream::new()?;
        let writer = DataWriter::CreateDataWriter(&stream)?;
        writer.WriteBytes(bytes)?;
        writer.StoreAsync()?.join()?;
        writer.FlushAsync()?.join()?;
        writer.DetachStream()?;
        stream.Seek(0)?;
        let random: IRandomAccessStream = stream.cast()?;
        Ok(Document::Pdf(PdfDocument::LoadFromStreamAsync(&random)?.join()?))
    }

    pub fn page_count(&self) -> windows::core::Result<u32> {
        match self {
            Document::Pdf(pdf) => pdf.PageCount(),
            Document::Image(_) => Ok(1),
        }
    }

    /// The page's physical size in inches, if the file states one (PDFs do;
    /// photos have no reliable physical size and are fitted to the paper).
    pub fn page_inches(&self, index: u32) -> windows::core::Result<Option<(f64, f64)>> {
        match self {
            Document::Pdf(pdf) => {
                // Size is in device-independent pixels (1/96 inch), after
                // the page's own rotation.
                let size = pdf.GetPage(index)?.Size()?;
                Ok(Some((size.Width as f64 / 96.0, size.Height as f64 / 96.0)))
            }
            Document::Image(_) => Ok(None),
        }
    }

    /// The page's pixel size at its natural resolution (images only).
    pub fn image_pixels(&self) -> windows::core::Result<Option<(u32, u32)>> {
        match self {
            Document::Image(file) => {
                let stream = file.OpenAsync(FileAccessMode::Read)?.join()?;
                let decoder = BitmapDecoder::CreateAsync(&stream)?.join()?;
                Ok(Some((decoder.OrientedPixelWidth()?, decoder.OrientedPixelHeight()?)))
            }
            Document::Pdf(_) => Ok(None),
        }
    }

    /// Renders one page. PDFs are drawn at exactly `width` × `height` pixels;
    /// images are decoded at their own size (GDI scales them when printing).
    pub fn render(&self, index: u32, width: u32, height: u32) -> windows::core::Result<Bitmap> {
        match self {
            Document::Pdf(pdf) => {
                let page = pdf.GetPage(index)?;
                let options = PdfPageRenderOptions::new()?;
                options.SetDestinationWidth(width)?;
                options.SetDestinationHeight(height)?;
                // BMP: no compression work for a bitmap that is decoded at once.
                options.SetBitmapEncoderId(BitmapEncoder::BmpEncoderId()?)?;
                let stream = InMemoryRandomAccessStream::new()?;
                page.RenderWithOptionsToStreamAsync(&stream, &options)?.join()?;
                stream.Seek(0)?;
                decode(&stream.cast()?)
            }
            Document::Image(file) => {
                let stream = file.OpenAsync(FileAccessMode::Read)?.join()?;
                decode(&stream)
            }
        }
    }
}

fn decode(stream: &IRandomAccessStream) -> windows::core::Result<Bitmap> {
    let decoder = BitmapDecoder::CreateAsync(stream)?.join()?;
    let pixels = decoder
        .GetPixelDataTransformedAsync(
            BitmapPixelFormat::Bgra8,
            BitmapAlphaMode::Straight,
            &BitmapTransform::new()?,
            ExifOrientationMode::RespectExifOrientation,
            ColorManagementMode::DoNotColorManage,
        )?
        .join()?
        .DetachPixelData()?;
    let mut bgra = pixels.to_vec();
    flatten_on_white(&mut bgra);
    Ok(Bitmap { width: decoder.OrientedPixelWidth()?, height: decoder.OrientedPixelHeight()?, bgra })
}

/// Paper is white: transparent areas must print as white, not black.
fn flatten_on_white(bgra: &mut [u8]) {
    for px in bgra.as_chunks_mut::<4>().0 {
        let alpha = px[3] as u32;
        if alpha != 255 {
            for channel in &mut px[..3] {
                *channel = ((*channel as u32 * alpha + 255 * (255 - alpha)) / 255) as u8;
            }
            px[3] = 255;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotation_moves_corners_clockwise() {
        // 2 × 1: left pixel red-ish (1), right pixel (2).
        let bitmap = Bitmap { width: 2, height: 1, bgra: vec![1, 1, 1, 255, 2, 2, 2, 255] };
        let turned = bitmap.rotate_clockwise();
        assert_eq!((turned.width, turned.height), (1, 2));
        // Clockwise: the left pixel ends on top.
        assert_eq!(turned.bgra[0], 1);
        assert_eq!(turned.bgra[4], 2);
    }

    #[test]
    fn greyscale_keeps_brightness_and_white() {
        let mut bitmap = Bitmap { width: 3, height: 1, bgra: vec![0, 0, 255, 255, 255, 255, 255, 255, 0, 0, 0, 255] };
        bitmap.make_greyscale();
        assert_eq!(bitmap.bgra, vec![76, 76, 76, 255, 255, 255, 255, 255, 0, 0, 0, 255]);
    }

    #[test]
    fn transparent_pixels_become_white() {
        let mut px = vec![0, 0, 0, 0, 10, 20, 30, 255];
        flatten_on_white(&mut px);
        assert_eq!(px, vec![255, 255, 255, 255, 10, 20, 30, 255]);
    }
}
