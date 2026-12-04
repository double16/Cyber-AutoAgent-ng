---
schema_version: 1
title: Image metadata extraction, manipulation and synthetic web testing
purpose: Prepare controlled image fixtures and distinguish metadata retention, exposure and downstream interpretation in web applications.
applicability:
  - An assigned web workflow accepts, transforms, serves images or displays extracted image metadata.
phases: [reconnaissance, hypothesis_generation, vulnerability_verification, execution, analysis]
active: true
triggers:
  - phases: [reconnaissance, hypothesis_generation]
    when: An assigned image upload, preview, conversion or gallery workflow exposes image-processing behavior or metadata fields.
    request: Image metadata extraction and synthetic fixture preparation for web testing
  - phases: [vulnerability_verification, execution, analysis]
    when: An assigned test concerns image metadata retention, privacy exposure or interpretation of metadata by an application sink.
    request: Controlled image metadata manipulation and downstream application validation
sources:
  - url: https://imagemagick.org/command-line-options/
    title: ImageMagick | Command-line Options
    retrieved_at: '2026-12-04'
    selection_reason: Primary reference for fixture construction, properties, transformations, frame operations and stripping.
  - url: https://imagemagick.org/formats/
    title: ImageMagick | Image Formats
    retrieved_at: '2026-12-04'
    selection_reason: Primary reference for raster and pseudo-formats and local capability discovery.
  - url: https://imagemagick.org/security-policy/
    title: ImageMagick | Security Policy
    retrieved_at: '2026-12-04'
    selection_reason: Local resource, coder, delegate and path restrictions affecting fixture preparation.
  - url: https://raw.githubusercontent.com/exiftool/exiftool/master/html/exiftool_pod.html
    title: exiftool Application Documentation
    retrieved_at: '2026-12-04'
    selection_reason: Upstream manual for grouped extraction, JSON, writes, deletion, selected-tag copying and backups.
source_coverage: >-
  Independently selected maintainer references support tooling capabilities and limitations.
  Controlled web comparisons, contextual injection probes and interpretation are original
  knowledge-allowed methodology, not proof of any application's vulnerability. Local format
  support and tag persistence require readback; no affected-version or parser-exploit claims are made.
---

# Image metadata extraction, manipulation and synthetic web testing

## Applicability and prerequisites

Use ImageMagick (`magick`) to create and transform raster pixels; use ExifTool (`exiftool`)
to inspect and edit embedded metadata. These are local fixture tools, not the subjects of
assessment. The subject is the authorized web application consuming the images. Equivalent
available capabilities may substitute if they preserve the controls and evidence below.

1. Identify the assigned upload, preview, conversion, retrieval or metadata-display workflow,
   its expected privacy/validation policy, required identity and permitted state changes.
   Local files are tooling artifacts, not evidence of target filesystem access.
2. Work in a fresh local artifact directory. Use the relative names below only inside it;
   keep originals and each variation separate. Use synthetic values, never personal photographs,
   real GPS locations or credentials. Retain commands, exit status, diagnostics and readbacks.
3. Record `magick -version`, `exiftool -ver`, `magick identify -list format` and
   `magick -list policy`. Reading and writing support differ by build and format. Do not disable
   policies or install delegates merely to make a recipe pass. Local policy says nothing about
   server policy. ImageMagick 6 uses different command entry points; record any adaptation.
4. Default to at most 256 by 256 pixels, two frames and 100 KiB per fixture, with a bounded
   local runtime. Measure actual output sizes. Match any larger boundary comparison to explicit
   operation limits. Do not generate expansion bombs or unbounded random corpora.

## Reconnaissance: inspect the image and its path

1. Preserve the original bytes and hash. Obtain images only through authorized interfaces.
   Record actual format, dimensions, frame count and metadata using both tools:

   ```sh
   magick identify -verbose input.jpg
   exiftool -G1 -a -s input.jpg
   exiftool -G1 -a -s -n -GPS:all -EXIF:Orientation input.jpg
   exiftool -j -G1:4 -a -s input.jpg > input-metadata.json
   ```

   Grouped text exposes tags with similar names in different namespaces. JSON keys need unique
   groups, including family 4 for duplicate instances; JSON with colliding tag names can omit
   values. `-n` avoids print conversions for numerical comparison. Preserve text as well as JSON.
2. Separate embedded EXIF/IPTC/XMP, PNG text and profiles from filesystem timestamps, paths,
   file size, calculated values and composite tags. File modification time is not necessarily
   camera capture time. Tool-computed properties are not necessarily bytes embedded in the file.
3. Trace acceptance, processing jobs, originals, thumbnails and displayed metadata separately.
   Record returned identifiers, served Content-Type/disposition, browser origin and authorized
   audience. A public thumbnail can differ from a private original. An extension alone does
   not identify the actual format, and upload success does not prove processing completed.

## Hypothesis generation

1. Using recorded observations, choose one question: metadata persistence, privacy exposure,
   orientation/dimension handling, format validation or a particular downstream interpretation
   sink. Define the expected policy and an observable contrary result before testing.
2. Plan a valid baseline, one field/feature variation, a plain-text marker, an inert syntax
   counterpart and a stripped counterpart. Use fresh markers and the same image, identity,
   upload options and processing path. Unknown sink behavior remains a prerequisite to resolve.
3. For injection, identify the relevant context: an HTML display, a template-rendered field or
   a command wrapper that consumes metadata. Do not infer a sink from an installed library,
   a field name or an error. Preserve the distinction between future tests and completed proof;
   do not upload or start processing jobs during hypothesis generation.

## Local fixture recipes

Run only the relevant recipes in the fresh artifact directory. Stop on failed commands;
inspect warnings and read back outputs before uploading. Shell snippets use literal single
quotes for untrusted tag values. For generated automation, use a subprocess argument list
with `shell=False`; never interpolate extracted metadata into a shell command or use `eval`.

### Generate images without source photographs

```sh
magick -size 64x64 xc:steelblue baseline.png
magick -size 64x64 gradient:navy-white gradient.png
magick -size 64x64 xc:none -fill orange -draw 'rectangle 8,8 55,55' transparent.png
magick -size 64x64 xc:white -fill black -draw 'circle 32,32 32,12' shape.png
magick baseline.png -background white -alpha remove -alpha off -quality 90 baseline.jpg
magick baseline.png -quality 80 baseline.webp
magick -delay 20 baseline.png shape.png -loop 0 two-frames.gif
magick identify baseline.png baseline.jpg baseline.webp two-frames.gif
```

Use PNG and JPEG first. WebP and GIF are optional when both local tools and the application
support them. These fixtures isolate solid colors, gradients, geometry, transparency and frame
handling. They do not require fonts, downloaded assets or AI image generation. Verify two
frames actually exist; successful encoding alone does not establish animation in the application.

For dimension or quality comparisons, derive a separately named file and change one property:

```sh
magick baseline.png -resize 32x32 smaller.png
magick baseline.png -quality 60 quality-60.jpg
magick baseline.png -quality 90 quality-90.jpg
```

Compare quality variants to each other, not to the PNG as if only quality changed across formats.
Encoded byte sizes need not match. JPEG is lossy; byte equality is not pixel equality.

### Add, change and copy selected metadata

```sh
exiftool -o tagged.jpg -EXIF:ImageDescription=CAA_META_BASELINE baseline.jpg
exiftool -o changed.jpg -EXIF:ImageDescription=CAA_META_CHANGED tagged.jpg
exiftool -o xmp.jpg -XMP-dc:Description=CAA_XMP_BASELINE baseline.jpg
exiftool -o iptc.jpg -IPTC:Caption-Abstract=CAA_IPTC_BASELINE baseline.jpg
exiftool -o gps.jpg -GPSLatitude=0 -GPSLatitudeRef=N -GPSLongitude=0 -GPSLongitudeRef=E baseline.jpg
exiftool -o oriented.jpg -EXIF:Orientation#=6 baseline.jpg
exiftool -o copied.jpg -tagsFromFile tagged.jpg -EXIF:ImageDescription baseline.jpg
exiftool -G1 -a -s tagged.jpg changed.jpg xmp.jpg iptc.jpg gps.jpg oriented.jpg copied.jpg
```

`-o` preserves the input under a separate output name. Without it, ExifTool normally retains
an `_original` backup on updates; avoid blanket `-overwrite_original` and account for backups
in cleanup. Do not rerun recipes into existing outputs without deciding which artifacts to retain.
Use group-qualified tags; writable tags and namespaces vary by file format. A warning,
unchanged file or missing readback field is a preparation failure, not application behavior.
An undefined-tag warning can accompany exit status zero and a copied output file; neither
status zero nor the presence of that output establishes that the intended tag was written.

Synthetic GPS values test a specified location-retention policy without exposing a person.
Orientation 6 tests a rotation hint; use the asymmetric `gradient.png` converted to JPEG when
visual rotation matters because a uniform square baseline cannot demonstrate it. Orientation,
dimensions and pixel data are different properties; do not patch structural headers as a shortcut.

ImageMagick can assign comments/properties while encoding, for example:

```sh
magick baseline.png -set comment CAA_PNG_COMMENT comment.png
exiftool -G1 -a -s comment.png
```

An in-memory property is not guaranteed to survive every encoder. Read the exact resulting
file. Prefer ExifTool for targeted metadata changes, and treat ImageMagick writes as potential
pixel re-encoding and profile changes.

### Remove fields and compare re-encoding

```sh
exiftool -o no-description.jpg -EXIF:ImageDescription= tagged.jpg
exiftool -o removed.jpg -all= tagged.jpg
magick tagged.jpg -strip reencoded.jpg
exiftool -G1 -a -s no-description.jpg removed.jpg reencoded.jpg
magick identify -verbose removed.jpg reencoded.jpg
```

Distinguish selected-field deletion, ExifTool's supported metadata removal and ImageMagick
re-encoding with stripping. None is a universal secure-erasure guarantee. Check all relevant
groups, thumbnails, profiles, original files and derivatives; inspect diagnostics. Filesystem
and computed tags may still be reported after embedded fields disappear. Removing color profiles
or orientation without normalizing pixels can change appearance. Do not claim stripping preserves
pixels; measure decoded pixels when that claim matters. A changed file hash alone is expected
after a metadata edit and cannot show whether the pixels changed.

For example, compare decoded pixels for the single-frame metadata-only edit:

```sh
magick compare -metric AE baseline.jpg tagged.jpg null:
```

An absolute-error count of zero supports equal decoded pixels for this pair. Control dimensions,
frame selection and orientation normalization before making the comparison; ImageMagick compare
returns a nonzero status for differing images, which must be interpreted rather than suppressed.

## Vulnerability verification: controlled web comparisons

1. Validate every fixture locally, then submit the baseline through the observed valid workflow.
   Preserve the request and response, processing/job result and retrieved output. Follow the
   existing file-upload technique for multipart framing and identity controls. Use normal
   interfaces with the required task identity, including anonymous access when assigned; do not
   guess target filesystem paths.
2. Submit one metadata-only variation, keeping content, field names, filename policy and media
   type consistent. Where supported, present every variant with the same multipart filename;
   distinct local evidence filenames must not introduce a transport variation. Retrieve the original and each accessible derivative separately. Extract
   metadata locally and compare to the recorded input. Track normalization, removal and copied
   values rather than relying on a success notification or gallery caption.
3. For privacy, compare the established permitted audience and stated retention policy with
   the actual retrieved embedded value or displayed field. Synthetic GPS or a description
   retained in an owner-only original is not inherently a disclosure. Public visibility may be
   intended; identify a specific forbidden exposure. Absence from a thumbnail says nothing about
   the original or other processing paths.
4. For orientation, dimensions, transparency and animation, compare accepted inputs with actual
   outputs and application behavior. Use asymmetric pixels for rotation. A normalized orientation,
   reduced frame count or format conversion can be legitimate. Validate policy rather than
   labelling every transformation or harmless type mismatch a vulnerability.
5. Where format validation is assigned, compare the valid file to a tiny invalid file and then
   to a separately named valid image with one extension or declared-media-type mismatch. Keep
   metadata manipulation distinct from these transport variations. Server-side rejection and
   client-only validation are different outcomes; acceptance needs a prohibited effect to matter.

### Context-specific metadata injection probes

Use this branch only for an assigned application sink. Put each value in a separate otherwise
equivalent image using a confirmed writable field, then read it back. The following examples use
EXIF ImageDescription; substitute the observed field/namespace and context rather than spraying tags.

```sh
exiftool -o plain.jpg -EXIF:ImageDescription=CAA_PROBE_A17 baseline.jpg
exiftool -o html.jpg '-EXIF:ImageDescription=<b data-caa="A17">CAA_PROBE_A17</b>' baseline.jpg
exiftool -o browser.jpg '-EXIF:ImageDescription=<svg onload="document.documentElement.setAttribute('\''data-caa-probe'\'','\''A17'\'')"></svg>' baseline.jpg
exiftool -o template.jpg '-EXIF:ImageDescription=CAA_A17_{{7*13}}' baseline.jpg
exiftool -o command.jpg '-EXIF:ImageDescription=CAA_A17_$(printf CAA_CMD_A17)' baseline.jpg
exiftool -G1 -a -s -EXIF:ImageDescription plain.jpg html.jpg browser.jpg template.jpg command.jpg
```

The quoted command-substitution text is literal file metadata and must not execute locally.
The command probe is a minimal example for a compatible shell context, not a universal wrapper
bypass. The template syntax is illustrative, not an engine fingerprint or proof by itself.

1. First locate where the plain marker appears. Examine raw responses and the resulting DOM
   or derived output. Plain-text reflection establishes data flow only. Never execute extracted
   text in a tester console or shell to create the expected result.
2. For HTML, compare rendered markup to a literal/escaped control in the same context. HTML
   interpretation and JavaScript execution are separate claims. For the browser probe, use only
   an owned test session; require the DOM attribute to be set by the served application content
   without manual script execution. Record origin and display context. Do not expose active
   fixtures to other users or use credential access or external exfiltration.
3. For templates, compare `CAA_A17_{{7*13}}` with the inert `CAA_A17_{ {7*13} }` and a second
   small expression with a different expected result. Require correlated expression evaluation,
   not an unrelated occurrence of `91`. Establish whether evaluation happened in server output
   or browser code before assigning a server-side consequence. Do not enumerate files or secrets.
4. For command interpretation, compare the literal probe with the inert
   `CAA_A17_$ (printf CAA_CMD_A17)` and the plain marker. Require attributable command-produced
   output or approved application telemetry; errors, delays, unchanged metadata and local
   ExifTool output are insufficient. If output is unobservable, retain an inconclusive result;
   do not escalate to sleep loops, filesystem writes or network callbacks to manufacture proof.
5. Repeat a decisive comparison with fresh markers if allowed. Use a separately generated
   baseline without the tested field and a field-deleted version as controls. Generated images
   can still contain other metadata; verify the tested field is absent. Re-encoding is an additional
   control with pixel/profile confounders, not an interchangeable metadata-only comparison.
   Record a negative control's exact bytes, and confirm it remains inert in the tested context.
6. URLs in metadata do not establish network fetching. If recorded behavior motivates an SSRF
   hypothesis, use the separate upload-processing SSRF technique for destination controls and
   backend attribution. Do not infer execution or fetching from metadata retention alone.

## Execution and cleanup

1. Demonstrate only the assigned verified consequence using the smallest fixture and an owned
   display/session. Existing upload, XSS, template or command-injection guidance may refine a
   demonstrated sink; this technique does not authorize broader exploitation or parser exploits.
2. Remove owned uploads, originals, generated previews and queued jobs through normal interfaces.
   Verify deletion where expected and record inaccessible derivatives or pending retries as gaps.
   Keep local evidence for the required retention period; account for ExifTool backups and JSON
   exports without deleting unrelated files. Do not silently erase original evidence.

## Analysis, evidence and limitations

1. Classify extraction, persistence, display, interpretation and policy violation separately.
   Distinguish tool preparation errors from application rejection, unsupported tags, removed fields,
   transformed pixels and asynchronous processing. A missing result can reflect cache, stale preview,
   failed job or an unobserved path; it does not prove sanitization.
2. Retain exact fixture bytes/hashes, sizes, dimensions and frames; selected namespace/tag and
   literal value; tool versions, commands, diagnostics and readbacks; upload/job/retrieval evidence;
   identity/audience, origin, controls, attributable effect and cleanup. Whole-file hashes identify
   artifacts; use decoded-pixel comparisons separately for pixel-preservation claims. Normalize
   volatile filesystem/composite fields when comparing semantic embedded metadata.
3. State the narrow supported, refuted or inconclusive hypothesis and untested formats/paths.
   Metadata removal is not comprehensive privacy assurance. Harmless marker retention is not
   injection. A library/version string is neither exploitability nor adversary behavior. Redact
   secret values from reports and exported logs; use synthetic markers throughout these recipes.

Matching triggers: an assigned avatar workflow creates previews; a gallery renders extracted
captions; an image API retains GPS in a retrieved derivative. Non-matching: generic multipart
syntax without an image workflow, an unrelated vulnerability name, or a request to audit the
local ImageMagick/ExifTool installation. This guidance supplies no parser-CVE exploitation,
tool vulnerability assessment, resource-exhaustion tests or completed target findings.
