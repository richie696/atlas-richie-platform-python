# atlas-richie-ocr-tesseract

Pass the directory containing Tesseract traineddata files to `TesseractOcr`.
Configure installed language packs in `OcrOptions`. The default uses Simplified
Chinese and English. Orientation detection also requires the OSD language pack.
The adapter bounds decoded image size and creates a separate native API instance
per input. For live tests set `ATLAS_TESSDATA` to a directory containing
`eng.traineddata`.
