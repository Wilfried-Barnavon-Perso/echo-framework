// Copyright (c) 2025-2026 Wilfried BARNAVON
// SPDX-License-Identifier: Apache-2.0

package video

import (
	"encoding/binary"
	"errors"

	"echo-desktop-agent/internal/config"
)

// PackVideoHeader encode l'en-tête vidéo 12 octets big-endian attendu par FrameCanvas.svelte.
func PackVideoHeader(width, height, x, y, w, h uint16) [12]byte {
	var hdr [12]byte
	binary.BigEndian.PutUint16(hdr[0:2], width)
	binary.BigEndian.PutUint16(hdr[2:4], height)
	binary.BigEndian.PutUint16(hdr[4:6], x)
	binary.BigEndian.PutUint16(hdr[6:8], y)
	binary.BigEndian.PutUint16(hdr[8:10], w)
	binary.BigEndian.PutUint16(hdr[10:12], h)
	return hdr
}

// PackJPEGFrame construit une trame binaire JPEG complète (0x01 + header 12B + JPEG).
func PackJPEGFrame(width, height, x, y, w, h uint16, jpegData []byte) []byte {
	hdr := PackVideoHeader(width, height, x, y, w, h)
	pkt := make([]byte, 1+12+len(jpegData))
	pkt[0] = config.ChanVideo
	copy(pkt[1:13], hdr[:])
	copy(pkt[13:], jpegData)
	return pkt
}

// PackH264Frame construit une trame binaire H.264 AVCC complète (0x01 + header [W,H,0,0,0,0] + uint16BE(cfgLen) + cfg + NALs).
func PackH264Frame(width, height uint16, avccConfig []byte, avccNALs []byte) []byte {
	hdr := PackVideoHeader(width, height, 0, 0, 0, 0)
	cfgLen := len(avccConfig)
	pkt := make([]byte, 1+12+2+cfgLen+len(avccNALs))
	pkt[0] = config.ChanVideo
	copy(pkt[1:13], hdr[:])
	binary.BigEndian.PutUint16(pkt[13:15], uint16(cfgLen))
	if cfgLen > 0 {
		copy(pkt[15:15+cfgLen], avccConfig)
	}
	copy(pkt[15+cfgLen:], avccNALs)
	return pkt
}

// SplitAnnexBNALs découpe un flux Annex-B (start codes 3 ou 4 octets) en unités NAL brutes.
func SplitAnnexBNALs(data []byte) [][]byte {
	var nals [][]byte
	n := len(data)
	i := 0

	findStartCode := func(pos int) (scStart int, scLen int) {
		for j := pos; j+2 < n; j++ {
			if data[j] == 0 && data[j+1] == 0 {
				if data[j+2] == 1 {
					return j, 3
				}
				if j+3 < n && data[j+2] == 0 && data[j+3] == 1 {
					return j, 4
				}
			}
		}
		return -1, 0
	}

	scStart, scLen := findStartCode(0)
	if scStart < 0 {
		return nil
	}
	i = scStart + scLen

	for i < n {
		nextStart, nextLen := findStartCode(i)
		var end int
		if nextStart < 0 {
			end = n
		} else {
			end = nextStart
		}
		// Retirer d'éventuels octets 0x00 de padding avant le prochain start code
		for end > i && data[end-1] == 0 {
			// Ne retirer les zéros finaux que s'il y a un start code suivant ou en fin de bloc
			if nextStart >= 0 {
				end--
			} else {
				break
			}
		}
		if end > i {
			nals = append(nals, data[i:end])
		}
		if nextStart < 0 {
			break
		}
		i = nextStart + nextLen
	}
	return nals
}

// BuildAVCCConfig construit un descripteur AVCDecoderConfigurationRecord (avcC) à partir de SPS et PPS.
func BuildAVCCConfig(sps, pps []byte) ([]byte, error) {
	if len(sps) < 4 || len(pps) < 1 {
		return nil, errors.New("SPS ou PPS invalide pour avcC")
	}
	if len(sps) > 65535 || len(pps) > 65535 {
		return nil, errors.New("SPS ou PPS trop volumineux")
	}
	out := make([]byte, 0, 11+len(sps)+len(pps))
	out = append(out,
		0x01,   // configurationVersion
		sps[1], // AVCProfileIndication
		sps[2], // profile_compatibility
		sps[3], // AVCLevelIndication
		0xFF,   // lengthSizeMinusOne = 3 (4 octets)
		0xE1,   // numOfSequenceParameterSets = 1
		byte(len(sps)>>8),
		byte(len(sps)&0xFF),
	)
	out = append(out, sps...)
	out = append(out,
		0x01, // numOfPictureParameterSets = 1
		byte(len(pps)>>8),
		byte(len(pps)&0xFF),
	)
	out = append(out, pps...)
	return out, nil
}

// AnnexBToAVCC convertit une unité d'accès Annex-B en charge AVCC (et avcC si IDR + SPS/PPS présents).
func AnnexBToAVCC(annexb []byte) (avccConfig []byte, avccPayload []byte, isKey bool, err error) {
	return annexBToAVCCStateful(annexb, nil, nil)
}

func annexBToAVCCStateful(annexb []byte, cachedSPS, cachedPPS *[]byte) (avccConfig []byte, avccPayload []byte, isKey bool, err error) {
	nals := SplitAnnexBNALs(annexb)
	if len(nals) == 0 {
		return nil, nil, false, nil
	}

	var sps, pps []byte
	if cachedSPS != nil && len(*cachedSPS) > 0 {
		sps = *cachedSPS
	}
	if cachedPPS != nil && len(*cachedPPS) > 0 {
		pps = *cachedPPS
	}

	for _, nal := range nals {
		if len(nal) == 0 {
			continue
		}
		nalType := nal[0] & 0x1F
		switch nalType {
		case 7: // SPS
			sps = append([]byte(nil), nal...)
			if cachedSPS != nil {
				*cachedSPS = sps
			}
		case 8: // PPS
			pps = append([]byte(nil), nal...)
			if cachedPPS != nil {
				*cachedPPS = pps
			}
		case 9: // AUD - ignoré
			continue
		case 1, 2, 3, 4, 5:
			if nalType == 5 {
				isKey = true
			}
			var lenBuf [4]byte
			binary.BigEndian.PutUint32(lenBuf[:], uint32(len(nal)))
			avccPayload = append(avccPayload, lenBuf[:]...)
			avccPayload = append(avccPayload, nal...)
		}
	}

	if isKey && len(sps) >= 4 && len(pps) >= 1 {
		avccConfig, err = BuildAVCCConfig(sps, pps)
		if err != nil {
			return nil, nil, false, err
		}
	}
	return avccConfig, avccPayload, isKey, nil
}
