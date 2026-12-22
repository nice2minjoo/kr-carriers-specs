# 통신사 규격 MCP DB 생성기

Windows에서 PDF와 Word 문서를 페이지별로 텍스트/OCR 추출하여 Markdown·JSON 및 MCP 서버용 SQLite 검색 DB를 생성하는 로컬 UI 도구입니다.

## 사용자 설치

배포된 `CarrierSpecsTool-Setup-x64.exe`를 실행하면 사용자 프로필에 설치됩니다. 관리자 권한이나 별도 Python/Tesseract 설치 없이 실행할 수 있으며, Tesseract와 `kor`, `eng` 언어 모델이 앱에 포함됩니다. Word 문서(`.doc`, `.docx`)를 처리하려면 해당 PC에 별도로 설치·인증된 Microsoft Word가 필요합니다. 설치 파일 생성은 아래 **개발 및 패키지 빌드**를 참고하세요.

## 개발 및 패키지 빌드

빌드 PC에는 Python 3.11 x64와 Inno Setup 6이 필요합니다. Tesseract와 `tessdata_best`의 `kor`, `eng` 모델도 필요합니다. 별도 설치가 없다면 다음 스크립트로 준비할 수 있으며, 기존 앱 설치가 있으면 빌드 스크립트가 포함된 OCR 런타임을 재사용합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_ocr.ps1
```

그다음 프로젝트 폴더에서 설치 프로그램을 생성합니다.

```powershell
powershell -ExecutionPolicy Bypass -File .\build_package.ps1
```

빌드 스크립트가 `.venv-build`에 Python 의존성을 설치하고, PyInstaller로 앱·OCR 실행 파일·언어 모델을 묶습니다. 설치 프로그램을 만들기 전에 패키징한 앱의 UI가 실제로 열리는지도 확인합니다. 결과는 `build\installer\CarrierSpecsTool-Setup-x64.exe`입니다. 개발 중 UI 실행은 `run.bat`을 사용합니다.

배포 패키지의 PyMuPDF 라이선스는 AGPL-3.0-or-later 또는 상용 라이선스입니다. 사내 배포 전에 [THIRD_PARTY_NOTICES.txt](./THIRD_PARTY_NOTICES.txt)를 확인하고 조직의 라이선스 담당자와 검토하세요.

디지털 텍스트 PDF는 OCR 없이도 처리할 수 있습니다. 텍스트가 없는 페이지는 Tesseract `kor+eng`, `tessdata_best`, 2200px(긴 쪽 기준), `--psm 3`으로 OCR합니다. OCR 사용 페이지는 Markdown front matter에 `status: ocr`로 표시합니다.

텍스트가 없는 스캔 페이지는 Tesseract `kor+eng`, `tessdata_best`, 2200px(긴 쪽 기준), `--psm 3`으로 OCR합니다. 짧은 원문 텍스트만 있다는 이유로 OCR하지 않으며, 텍스트가 적고 이미지 영역이 큰 혼합 페이지는 이미지 OCR로 보완하되 기존 PDF 텍스트를 유지합니다. OCR 사용 페이지는 Markdown front matter에 `status: ocr`로 표시합니다.

## 사용

1. **생성 · 갱신** 탭에서 문서·청크·페이지 수, DB 크기를 확인하고 실행 로그에서 변경 확인 결과를 봅니다.
2. 같은 탭에서 원본 및 결과 폴더를 선택합니다.
3. **문서 검색**에서 제목·경로·문서 본문·통신사로 문서를 찾습니다. 본문 검색은 FTS5 색인을 사용하며 첫 매칭 페이지와 발췌문을 표시합니다. 행을 더블클릭하면 Markdown을 열고, 하단 버튼은 선택 문서의 원본 또는 Markdown 폴더를 엽니다.
4. 스캔 PDF가 있으면 Tesseract 실행 파일과 OCR 언어(`kor+eng`)를 확인합니다.
5. **변환 및 DB 생성**을 누릅니다. 암호화된 PDF가 있으면 문서 암호 입력 창이 열리며, 입력한 암호는 해당 실행의 모든 암호화 PDF에 적용됩니다.
6. 진행 상태, 경과 시간, 로그를 확인합니다. 작업이 끝나면 완료 요약과 오류 상세를 실행 내역에서 확인할 수 있습니다.

마지막으로 선택한 폴더와 OCR 설정은 Windows 사용자 프로필의 `AppData\Local\CarrierSpecsTool\settings.json`에 저장됩니다. 문서 암호는 저장하지 않습니다.

## 생성 결과

```text
결과 폴더/
  specs_YYYYMMDD_HHMMSS.sqlite3  # 생성 시각별 검색 DB 스냅샷
  specs.sqlite3             # 이전 상세 스키마 DB(있으면 관리자에서 읽기 전용 인식)
  markdown/                 # 원본 하위 폴더 구조를 유지한 검토용 Markdown
    SK/
    KT/
    LGU+/
  structured/               # 같은 폴더 구조의 페이지·OCR JSON
    SK/
    KT/
    LGU+/
  reports/latest-run.json   # 처리 결과, 오류, OCR/표 검수 권장 항목
  .cache/extracted/         # SHA-256 기반 추출 캐시
```

Markdown·JSON은 선택한 원본 폴더 기준 하위 경로를 그대로 유지해 저장합니다. Markdown에는 페이지별 정리본과 원문 추출을 함께 기록합니다. 정리본은 문장 중간의 줄바꿈을 보수적으로 합치고, 항목/제목이나 일부 표 형식처럼 보이는 줄 경계는 유지합니다. 표 셀 구조를 새로 추측하지는 않습니다. PDF 원문 대조를 위해 추출 원문은 별도로 남깁니다.

Word 문서는 읽기 전용으로 열고 매크로 실행을 비활성화한 뒤 임시 PDF로 렌더링해 기존 PDF 추출을 적용합니다. 임시 PDF는 정상 처리 및 오류 시 삭제하며 결과 폴더에 저장하지 않습니다. 앱이 비정상 종료되면 시스템 임시 폴더에 남을 수 있습니다. 기록된 페이지 번호는 변환 당시 Word가 렌더링한 PDF 기준이므로 원본 Word의 화면·인쇄 설정에 따라 달라질 수 있습니다. 암호, 보안 정책 또는 Word 오류 등으로 처리하지 못한 문서는 오류로 보고하며 기존 DB를 유지합니다.

## MCP 호환 SQLite 스키마

새로 생성되는 DB는 기존 MCP 서버와 동일한 핵심 스키마를 사용합니다.

```text
documents
  id                    INTEGER PRIMARY KEY
  path                  MCP가 반환하는 Markdown 경로
  title
  carrier               SKT / KT / LGU+ / common / standard
  source_path           원본 PDF·Word 상대 경로
  modified
  pages
  size_bytes
  status
  chars
  duplicate_group
  keep
  sha256                관리자 변경 확인용 파일 해시
  ocr_page_count        관리자 통계용
  updated_at            생성 시각

chunks
  id
  document_id
  page_number
  text                  검색용 정리본

chunks_fts
  text                  기존 MCP 서버용 FTS5 색인
```

`documents`의 `id/path/carrier/source_path/pages`와 `chunks`의 `document_id/page_number/text`는 기존 MCP `search_specs`, `list_specs`, `read_spec_page`가 그대로 사용합니다. `sha256`, `ocr_page_count`, `updated_at`는 관리자 기능용 추가 컬럼이며 MCP 검색 결과에는 영향을 주지 않습니다.

원문과 정리본은 Markdown·JSON에 보존하고 DB에는 검색용 정리본만 저장합니다. 따라서 MCP DB는 원문 페이지를 별도로 중복 저장하지 않습니다. 원문 대조는 Markdown 또는 원본 PDF·Word에서 수행합니다.

DB 생성은 기존 파일을 덮어쓰지 않고 임시 DB를 처음부터 만든 뒤 `specs_YYYYMMDD_HHMMSS.sqlite3` 스냅샷으로 저장합니다. 실패한 빌드는 기존 최신 스냅샷을 유지하며, UI와 변경 확인은 가장 최근 DB를 자동으로 사용합니다. 같은 입력을 다시 생성해도 각 DB 안에서 문서나 청크가 누적되지 않습니다. FTS5는 `chunks`를 외부 콘텐츠로 사용해 동일한 본문 사본을 별도로 중복 저장하지 않습니다.

변환 오류가 있어도 하나 이상의 문서가 성공하면 실패 문서를 제외한 새 날짜·시간 DB 스냅샷을 생성합니다. 실행 리포트와 진행 내역에 누락 파일과 오류 원인을 남기며, 이전 스냅샷은 그대로 보존됩니다. 성공 문서가 하나도 없거나 DB 빌드 자체가 실패한 경우에만 새 스냅샷을 만들지 않습니다. 완전히 빈 페이지로 확인된 경우에는 해당 페이지를 빈 텍스트로 보존하고 보고서에 기록합니다. 이미지나 도형이 있는 페이지에서 OCR 결과가 비어 있으면 누락을 피하기 위해 오류로 처리합니다. OCR 사용 페이지는 검수 권장 항목으로 보고서에 기록되며, 규격값·단위는 원본과 대조해야 합니다.

내용이 같은 PDF·Word 문서는 SHA-256 기반 캐시를 재사용합니다. Word의 렌더링 환경(설치된 글꼴이나 Word 버전)이 달라져도 원본 파일이 같으면 기존 캐시가 재사용됩니다. DB는 매 실행 시 현재 원본 폴더의 성공한 문서 전체를 기준으로 다시 만듭니다. 따라서 원본 폴더에서 삭제된 문서는 다음 성공 실행 때 DB에서도 제외됩니다.

## 주의 사항

- 이 도구는 문서 내용을 외부 서비스로 전송하지 않습니다.
- PyMuPDF는 AGPL 라이선스가 적용됩니다. 사내 배포·상용 활용 전에 조직의 라이선스 정책과 PyMuPDF 라이선스 조건을 확인하세요.
- 줄바꿈 정리는 규칙 기반이므로 모든 표·다단 편집을 완벽히 해석하지는 못합니다. 원문 추출은 Markdown·JSON에 보존되므로, 숫자·표·항목 관계가 중요한 답변은 원본 페이지 또는 생성된 Markdown과 대조해야 합니다.
- OCR 결과는 잘못된 숫자나 단위를 포함할 수 있습니다. OCR 사용 페이지의 규격값은 반드시 PDF와 대조하세요.
- MCP 서버로 DB를 복사하기 전 작업이 끝났는지 확인하세요. 운영 중인 SQLite DB를 직접 덮어쓰지 말고, 새 파일을 배포한 뒤 서버가 새 DB를 사용하도록 전환하세요.

## 테스트

```powershell
py -3 -m unittest discover -s tests -v
```
