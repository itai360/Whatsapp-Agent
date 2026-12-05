package main

// Media download / upload. Based on upstream downloadMedia,
// extractDirectPathFromURL, MediaDownloader and sendWhatsAppMessage.
// Fixes:
//   * path traversal: document file names come from the remote sender and were
//     joined into the path unchecked (and /api/send accepted any local path -
//     upstream issue #241). Names are now sanitised and every path is checked
//     to stay inside MEDIA_DIR.
//   * 403 on download (upstream issue #344): the signed query string was
//     stripped from the direct path. We prefer the message's own DirectPath
//     and otherwise keep the query string.
//   * files are written 0600 in 0700 directories, with a size limit, and are
//     named by message ID so they never overwrite each other.

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"unicode"

	"go.mau.fi/whatsmeow"
	"go.mau.fi/whatsmeow/proto/waE2E"
	"google.golang.org/protobuf/proto"
)

// MediaDownloader implements whatsmeow.DownloadableMessage (upstream).
type MediaDownloader struct {
	URL           string
	DirectPath    string
	MediaKey      []byte
	FileLength    uint64
	FileSHA256    []byte
	FileEncSHA256 []byte
	MediaType     whatsmeow.MediaType
}

func (d *MediaDownloader) GetDirectPath() string             { return d.DirectPath }
func (d *MediaDownloader) GetURL() string                    { return d.URL }
func (d *MediaDownloader) GetMediaKey() []byte               { return d.MediaKey }
func (d *MediaDownloader) GetFileLength() uint64             { return d.FileLength }
func (d *MediaDownloader) GetFileSHA256() []byte             { return d.FileSHA256 }
func (d *MediaDownloader) GetFileEncSHA256() []byte          { return d.FileEncSHA256 }
func (d *MediaDownloader) GetMediaType() whatsmeow.MediaType { return d.MediaType }

// extractDirectPathFromURL keeps the signed query string (fix for #344).
func extractDirectPathFromURL(raw string) string {
	u, err := url.Parse(raw)
	if err != nil || u.Path == "" {
		parts := strings.SplitN(raw, ".net/", 2)
		if len(parts) < 2 {
			return raw
		}
		return "/" + parts[1]
	}
	p := u.EscapedPath()
	if u.RawQuery != "" {
		p += "?" + u.RawQuery
	}
	return p
}

// sanitizeFilename turns an attacker-controlled name into a safe basename.
func sanitizeFilename(name string) string {
	name = strings.ReplaceAll(name, "\\", "/")
	name = filepath.Base(name)
	var b strings.Builder
	for _, r := range name {
		switch {
		case r == '/' || r == 0 || unicode.IsControl(r):
			continue
		case unicode.IsLetter(r) || unicode.IsDigit(r) || strings.ContainsRune("._- ()[]", r):
			b.WriteRune(r)
		default:
			b.WriteRune('_')
		}
	}
	out := strings.TrimLeft(strings.TrimSpace(b.String()), ".")
	if out == "" {
		out = "file"
	}
	if len(out) > 120 {
		ext := filepath.Ext(out)
		if len(ext) > 16 {
			ext = ""
		}
		out = out[:120-len(ext)] + ext
	}
	return out
}

func chatDirName(chatJID string) string {
	sum := sha256.Sum256([]byte(chatJID))
	return hex.EncodeToString(sum[:8])
}

// safeJoin returns base/rel only if the result stays inside base.
func safeJoin(base, rel string) (string, error) {
	absBase, err := filepath.Abs(base)
	if err != nil {
		return "", err
	}
	p := filepath.Clean(filepath.Join(absBase, rel))
	if p != absBase && !strings.HasPrefix(p, absBase+string(os.PathSeparator)) {
		return "", errors.New("path escapes media directory")
	}
	return p, nil
}

func waMediaType(t string) (whatsmeow.MediaType, error) {
	switch t {
	case "image":
		return whatsmeow.MediaImage, nil
	case "video":
		return whatsmeow.MediaVideo, nil
	case "audio":
		return whatsmeow.MediaAudio, nil
	case "document":
		return whatsmeow.MediaDocument, nil
	}
	return "", fmt.Errorf("unsupported media type: %s", t)
}

type DownloadResult struct {
	MediaType, Filename, MimeType, RelPath, AbsPath string
	Size                                            int64
}

// downloadMedia (upstream) - policy checks are done by the caller.
func (b *Bridge) downloadMedia(ctx context.Context, messageID, chatJID string, assistant bool) (*DownloadResult, error) {
	mi, err := b.store.GetMediaInfo(messageID, chatJID, assistant)
	if err != nil {
		return nil, fmt.Errorf("failed to find message: %v", err)
	}
	if mi.Deleted {
		return nil, errors.New("message was deleted by its sender")
	}
	if mi.MediaType == "" {
		return nil, errors.New("not a media message")
	}
	if b.cfg.MaxMediaBytes > 0 && int64(mi.FileLength) > b.cfg.MaxMediaBytes {
		return nil, fmt.Errorf("media is %d bytes, above MAX_MEDIA_MB", mi.FileLength)
	}
	rel := filepath.Join(chatDirName(chatJID), sanitizeFilename(messageID)+"_"+sanitizeFilename(mi.Filename))
	abs, err := safeJoin(b.cfg.MediaDir, rel)
	if err != nil {
		return nil, err
	}
	res := &DownloadResult{MediaType: mi.MediaType, Filename: sanitizeFilename(mi.Filename), MimeType: mi.MimeType, RelPath: rel, AbsPath: abs}
	if fi, err := os.Stat(abs); err == nil {
		res.Size = fi.Size()
		return res, nil
	}
	if (mi.URL == "" && mi.DirectPath == "") || len(mi.MediaKey) == 0 || len(mi.FileSHA256) == 0 || len(mi.FileEncSHA256) == 0 || mi.FileLength == 0 {
		return nil, errors.New("incomplete media information for download")
	}
	if b.client == nil || !b.client.IsConnected() {
		return nil, errors.New("not connected to WhatsApp")
	}
	mt, err := waMediaType(mi.MediaType)
	if err != nil {
		return nil, err
	}
	dp := mi.DirectPath
	if dp == "" {
		dp = extractDirectPathFromURL(mi.URL)
	}
	data, err := b.client.Download(ctx, &MediaDownloader{
		URL: mi.URL, DirectPath: dp, MediaKey: mi.MediaKey, FileLength: mi.FileLength,
		FileSHA256: mi.FileSHA256, FileEncSHA256: mi.FileEncSHA256, MediaType: mt,
	})
	if err != nil {
		return nil, fmt.Errorf("failed to download media: %v", err)
	}
	if err := os.MkdirAll(filepath.Dir(abs), 0o700); err != nil {
		return nil, fmt.Errorf("failed to create chat directory: %v", err)
	}
	if err := writeFileAtomic(abs, data, 0o600); err != nil {
		return nil, fmt.Errorf("failed to save media file: %v", err)
	}
	res.Size = int64(len(data))
	b.store.SetLocalPath(messageID, chatJID, rel, assistant)
	return res, nil
}

// mimeForUpload - upstream extension switch, kept.
func mimeForUpload(filename, knownMime string) (whatsmeow.MediaType, string) {
	ext := strings.ToLower(strings.TrimPrefix(filepath.Ext(filename), "."))
	switch ext {
	case "jpg", "jpeg":
		return whatsmeow.MediaImage, "image/jpeg"
	case "png":
		return whatsmeow.MediaImage, "image/png"
	case "gif":
		return whatsmeow.MediaImage, "image/gif"
	case "webp":
		return whatsmeow.MediaImage, "image/webp"
	case "ogg", "opus":
		return whatsmeow.MediaAudio, "audio/ogg; codecs=opus"
	case "mp4":
		return whatsmeow.MediaVideo, "video/mp4"
	case "mov":
		return whatsmeow.MediaVideo, "video/quicktime"
	}
	if knownMime == "" {
		knownMime = "application/octet-stream"
	}
	return whatsmeow.MediaDocument, knownMime
}

// buildMediaMessage - the media half of upstream sendWhatsAppMessage.
func (b *Bridge) buildMediaMessage(ctx context.Context, data []byte, filename, knownMime, caption string) (*waE2E.Message, error) {
	mediaType, mimeType := mimeForUpload(filename, knownMime)
	resp, err := b.client.Upload(ctx, data, mediaType)
	if err != nil {
		return nil, fmt.Errorf("error uploading media: %v", err)
	}
	msg := &waE2E.Message{}
	switch mediaType {
	case whatsmeow.MediaImage:
		msg.ImageMessage = &waE2E.ImageMessage{
			Caption: proto.String(caption), Mimetype: proto.String(mimeType), URL: &resp.URL, DirectPath: &resp.DirectPath,
			MediaKey: resp.MediaKey, FileEncSHA256: resp.FileEncSHA256, FileSHA256: resp.FileSHA256, FileLength: &resp.FileLength,
		}
	case whatsmeow.MediaAudio:
		seconds, waveform, err := analyzeOggOpus(data)
		if err != nil {
			return nil, fmt.Errorf("failed to analyze Ogg Opus file: %v", err)
		}
		msg.AudioMessage = &waE2E.AudioMessage{
			Mimetype: proto.String(mimeType), URL: &resp.URL, DirectPath: &resp.DirectPath, MediaKey: resp.MediaKey,
			FileEncSHA256: resp.FileEncSHA256, FileSHA256: resp.FileSHA256, FileLength: &resp.FileLength,
			Seconds: proto.Uint32(seconds), PTT: proto.Bool(true), Waveform: waveform,
		}
	case whatsmeow.MediaVideo:
		msg.VideoMessage = &waE2E.VideoMessage{
			Caption: proto.String(caption), Mimetype: proto.String(mimeType), URL: &resp.URL, DirectPath: &resp.DirectPath,
			MediaKey: resp.MediaKey, FileEncSHA256: resp.FileEncSHA256, FileSHA256: resp.FileSHA256, FileLength: &resp.FileLength,
		}
	default:
		msg.DocumentMessage = &waE2E.DocumentMessage{
			Title: proto.String(filename), FileName: proto.String(filename), Caption: proto.String(caption),
			Mimetype: proto.String(mimeType), URL: &resp.URL, DirectPath: &resp.DirectPath, MediaKey: resp.MediaKey,
			FileEncSHA256: resp.FileEncSHA256, FileSHA256: resp.FileSHA256, FileLength: &resp.FileLength,
		}
	}
	return msg, nil
}
