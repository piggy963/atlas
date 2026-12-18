# Project rationale

- Students applying to labs for summer research/masters theses are often expected to directly approach lab PIs for application  
- Part of the process is to research and find relevant labs that match interests and skills  
- Lab official websites may be outdated, no standardised format across institutions  
- Takes time to identify relevant articles and read them, no streamlined process for identifying interest and skill match

A centralised database cataloguing each potential lab based on research categories and methods can greatly speed up the workflow.

# Objective

To develop an open-source, comprehensive and continuously updated database of life sciences research groups, designed specifically to support undergraduate and master's students in discovering research placements and thesis opportunities.

The platform aims to overcome the fragmented nature of existing institutional directories and the incomplete coverage of voluntary laboratory registration systems. By independently collecting and reconciling information from research group directories, principal investigator profiles, scientific publications and institutional resources, the database will provide standardised, evidence-backed profiles of research groups.

Alongside conventional research classifications, the platform will identify experimental and computational methods employed by each laboratory, enabling students to discover research groups based on their scientific interests, existing expertise and desired learning outcomes.

The initial prototype will focus on comprehensive coverage of life sciences research groups within the University of Cambridge and Cambridge-based MRC institutes and units, with the longer-term objective of extending coverage across the United Kingdom, European Union and Switzerland.

# Existing tools

| Tool | Strengths | Weaknesses |
| :---- | :---- | :---- |
| [Scieguide](https://bts-ev.de/en/career-orientation/research-group-database) | Informative layout | Incomplete coverage, relies on self reporting |
| Labmap |  | Currently down |
| [Labscout](https://devpost.com/software/labscout-2c3hq4?googsrc=ai-uk) | Basically this project, but on the fly Spawns agents on the spot to trawl through data and find matches | Hackathon project, deployment currently unreachable Only covers UIUC |
| [Labra](https://labra.to/) | Closest in vision to this project | Capabilities advertised, deployment not ready |
| [JoinALab](http://joinalab.com) | Clean search interface, data presented is streamlined | Limited to US universities |
| [Find Research Labs](https://findresearchlabs.com/) | Clean interface, clear information Recruiting info present | Coverage limited to US and unclear if complete |
| [Bibby](https://trybibby.com/lab-search?googsrc=ai-uk) | Draws data from publications | Paid Unclear coverage |
|  |  |  |

# 

# What is missing

- Complete coverage  
  - Most tools do not fully cover UK/EU labs, or rely on self reporting  
  - Could build some sort of coverage metric into the tool  
- Matchmaking  
  - Lack clear identification of research area and techniques  
  - Lab ability to match to user’s own skillset and interests  
- Recruitment data  
  - E.g. lab actively states its hiring on its page, lab is actively affiliated with a programme  
- PI/lab integration unclear

# Proposed features

| Category | Proposed fields | Priority |
| ----- | ----- | ----- |
| Identity | Lab name, institution, department, location, website, active status | Essential |
| PI information | Name, current position, research background, ORCID, official profile | Essential |
| Research description | Broad direction, current research themes, recent developments | Essential |
| Research output | Selected recent publications, relevant research projects | Essential |
| Biological classification | Research field, biological system, research question, application | Essential |
| Methods | Experimental techniques, computational methods, model organisms | Essential |
| Contact | Official professional contact route | Essential |
| Application policy | Direct enquiries, programme-based recruitment, restrictions | Essential |

Classify labs using tag based system for research direction and techniques, e.g. cryo EM, virology, synthetic biology. User can self report interests, proposed research directions, skillset. Simple algorithm can be used to match user to most suitable lab.

Future expansions can include NLP abilities for extracting signals from CVs or separate databases that track employment history of each lab. Chat says such data is publicly available and extractable

# Data sources

- OpenAlex: research publication database with API integration  
- OBI/EDAM/MEsH: biological classification for research areas, useful for assigning tags

Two separate sources: publication \+ institutional

- Institutional data may be outdated/incomplete, publications can better show research directions/trend  
- Separate databases for PI and lab, need to somehow resolve the two into common entities

# Methodology

## **1\. Project architecture**

The project will be divided into two independent components:

* **Data collection and processing pipeline:** Responsible for discovering, collecting, reconciling, classifying and maintaining research group information. This will constitute the primary development effort.  
* **Frontend website:** Responsible for presenting laboratory profiles and providing search, filtering and applicant matching functionality.

Data will be collected and processed periodically rather than retrieved on demand. This reduces operating costs, improves reproducibility and enables systematic assessment of database coverage.

The collection architecture will be modelled on JoinALab, using shared collection engines, institution-specific configurations, standardised data schemas and scheduled refreshes.

## **2\. Data collection and processing pipeline**

### **2.1 Institution and source registry**

Maintain a central registry of supported institutions, departments and research centres.

Each institution will have a configuration file specifying:

* Institutional identifiers and organisational structure.  
* Research group and faculty directory URLs.  
* Relevant recruitment and programme websites.  
* Collection mechanisms (HTML, JSON, API, etc.).  
* Parsing rules and pagination settings.  
* Expected coverage and refresh frequency.

New institutions should be added primarily through configuration files rather than modifications to the core collection engine.

### **2.2 Shared collection infrastructure**

Develop reusable collection engines responsible for:

* HTTP requests, pagination and rate limiting.  
* Retrieval of structured API data or HTML.  
* Local caching and change detection.  
* Text extraction and cleaning.  
* Normalisation into standardised record schemas.  
* Logging, error handling and retry mechanisms.

Structured institutional APIs should be preferred over HTML scraping where available. Browser automation should only be introduced where necessary and permitted.

**Tools:** Python, httpx, BeautifulSoup, trafilatura, Pydantic; optionally Playwright.

### **2.3 Sub-pipeline A — Laboratory discovery**

**Objective:** Enumerate all identifiable life sciences research groups within supported institutions.

**Inputs:**

* Departmental research group directories.  
* Institutional research theme directories.  
* Independent laboratory websites.

**Process:**

1. Retrieve institutional research group listings.  
2. Extract laboratory names, affiliations and profile URLs.  
3. Follow relevant laboratory and research pages.  
4. Extract group leaders, descriptions, research directions and contact routes.  
5. Normalise information into candidate laboratory records.

**Output:** Candidate laboratory database with source provenance.

### **2.4 Sub-pipeline B — PI discovery**

**Objective:** Independently identify research group leaders and discover groups potentially missed by laboratory directories.

**Inputs:**

* Institutional faculty directories.  
* Official researcher profiles.  
* ORCID and OpenAlex researcher records.

**Process:**

1. Enumerate academic researchers from institutional directories.  
2. Identify individuals leading independent research groups.  
3. Extract current affiliations, positions, research backgrounds and profile URLs.  
4. Resolve external researcher identifiers.  
5. Identify associated laboratory websites and research groups.

**Output:** Candidate PI database with associated laboratory relationships.

### **2.5 Sub-pipeline C — Recruitment and opportunities**

**Objective:** Identify realistic application pathways for undergraduate and master's students.

**Inputs:**

* Laboratory recruitment and alumni pages.  
* Institutional internship programmes.  
* Master's project and supervisor directories.  
* External studentship and funding programmes.

**Process:**

1. Identify student-specific recruitment information.  
2. Extract application routes, eligibility, deadlines and funding conditions.  
3. Identify documented historical student placements where available.  
4. Distinguish current vacancies from historical recruitment and general enquiry policies.  
5. Associate each record with the relevant laboratories or institutions.

**Output:** Separate opportunity and recruitment evidence database.

Detailed historical placement tracking may be deferred until the core pipeline is operational.

### **2.6 Sub-pipeline D — Entity resolution**

**Objective:** Reconcile independently collected laboratory and PI records.

**Process:**

1. Standardise institutional identities using ROR identifiers.  
2. Match researcher records using ORCID, OpenAlex IDs and official institutional profiles.  
3. Compare laboratory names, URLs, affiliations and leadership.  
4. Merge confirmed duplicate records while preserving original source information.  
5. Identify laboratories with multiple PIs and PIs with multiple affiliations.  
6. Flag unmatched or conflicting records for manual review.

Persistent internal identifiers will be assigned to laboratories and researchers. These must remain stable across updates and institutional changes.

**Output:** Reconciled laboratory, PI and institutional records.

### **2.7 Sub-pipeline E — Publication enrichment**

**Objective:** Supplement institutional descriptions with recent scientific output.

**Inputs:** Confirmed PI identities and laboratory publication lists.

**Sources:** OpenAlex, Europe PMC and official laboratory publication pages.

**Process:**

1. Retrieve recent publications associated with confirmed researchers.  
2. Deduplicate publications using DOI or other persistent identifiers.  
3. Assess relevance to the current laboratory using affiliation, publication date and authorship information.  
4. Retrieve titles, abstracts, research classifications and permitted full-text articles.  
5. Extract relevant methods sections where available.  
6. Associate publications with laboratories and individual researchers.

Historical PI publications will be distinguished from the current laboratory's output.

**Output:** Publication database and research evidence for each laboratory.

### **2.8 Sub-pipeline F — Scientific classification**

**Objective:** Generate standardised research profiles suitable for searching and matching.

**Inputs:** Laboratory descriptions, publication metadata, methods sections and project descriptions.

**Process:**

1. Develop controlled vocabularies for research topics, biological systems and research techniques.  
2. Incorporate relevant terminology from OBI, EDAM and MeSH.  
3. Extract candidate tags using keyword matching and synonym dictionaries.  
4. Aggregate evidence across sources, accounting for recency and publication attribution.  
5. Generate concise laboratory descriptions from the collected evidence.  
6. Distinguish confirmed capabilities from inferred or collaborative research methods.

Initial implementation will use deterministic rules and template-based descriptions. Local or paid language models may subsequently improve extraction and summarisation.

**Output:** Standardised research descriptions, biological classifications and method tags, linked to supporting evidence.

### **2.9 Sub-pipeline G — Validation and quality control**

**Objective:** Ensure database accuracy, completeness and reliability.

Validation will include:

* Schema and required-field checks.  
* Duplicate detection and persistent identifier checks.  
* Verification of PI–laboratory relationships.  
* Research and method classification accuracy.  
* Recruitment claim verification.  
* Institutional coverage audits.  
* Detection of failed or incomplete collection runs.

Ambiguous records will be added to a manual review queue. Failed collection runs must not automatically overwrite or deactivate previously verified records.

A manually curated reference dataset will be used to evaluate automated collection and classification performance.

### **2.10 Sub-pipeline H — Storage and public export**

Store reconciled records in a relational SQLite database containing separate tables for:

* Institutions and departments.  
* Laboratories.  
* Researchers.  
* Publications.  
* Research topics and methods.  
* Opportunities and recruitment evidence.  
* Sources and verification records.

Many-to-many relationships will represent laboratory affiliations, leadership, publications, tags and programme participation.

Validated public records will be exported into standardised JSON files, organised by institution. Raw website data, private review records and credentials will be excluded from public exports.

## **3\. Database maintenance**

A central refresh controller will coordinate individual collection engines and enrichment pipelines.

Two refresh modes will be implemented:

* **Routine refresh:** Check directories, recruitment pages, new publications and changed source information.  
* **Deep refresh:** Revisit laboratory and researcher profiles, reconcile identities, reclassify research and regenerate summaries.

Updates will initially be executed locally, with subsequent automation through GitHub Actions.

Each source will retain its first-seen, last-seen and last-successfully-checked dates. Data quality checks will be performed before publishing updated datasets.

## **4\. Frontend website**

The initial website will be statically generated using exported JSON data, eliminating the need for a continuously running backend or hosted database.

Core features:

* Searchable laboratory and PI directory.  
* Filters for institution, research field and methods.  
* Individual laboratory profiles with relevant publications and source links.  
* Student recruitment and application information.  
* Tag-based matching against declared research interests, existing skills and desired skills.  
* Institutional coverage statistics.

Matching will initially be performed within the user's browser. NLP-based search, CV matching, accounts and synchronised shortlists will be considered after validation of the core product.

**Proposed technology:** Astro, TypeScript and JavaScript-based search.

## **5\. Infrastructure and costs**

Initial development will prioritise free and open-source infrastructure:

| Component | Proposed solution |
| ----- | ----- |
| Version control | GitHub |
| Processing | Local Python environment |
| Database | SQLite |
| Scientific data | OpenAlex, Europe PMC, ROR and ORCID |
| Classification | Controlled vocabularies and rule-based extraction |
| Automation | GitHub Actions |
| Hosting | Cloudflare Pages or GitHub Pages |

Expected initial monetary infrastructure cost: approximately £0, assuming usage remains within free API and hosting allowances.

Future expansion may involve PostgreSQL, dedicated collection workers, additional AI processing and society-supported hosting.

## **6\. Development strategy**

1. Establish the data schema and manually curated reference dataset.  
2. Implement shared collection infrastructure.  
3. Develop laboratory and PI collectors for Cambridge Genetics.  
4. Implement entity resolution and publication enrichment.  
5. Develop scientific classification and validation.  
6. Extend collection to Biochemistry and MRC LMB.  
7. Implement basic recruitment information extraction.  
8. Develop and deploy the frontend.  
9. Evaluate coverage, accuracy and usability before expanding across Cambridge.  
10. Introduce automated refreshes and onboard additional institutions.

 

# Potential issues

- Webscraping: institutional data sources may not allow webscraping for data collection  
  - Fix: unknown, acknowledge limitation?
- Manual review necessary for ambiguous cases, e.g. Prof. 'Ash' vs 'Ashraf' are the same person with different names used at different places
  - Fix: potentially hook into LLM api, but will cost us. analyse scope after collection logic is finalised
  - add option for manual review, hardcode human decisions e.g. 'Ash' and 'Ashraf' ARE the same person
- Maintenance: data change over time, proposed to update every quarter/half year  
  - Fix: automation of data collection for long term, open sourcing for collaboration
- Scientific classification: keyword matching may be too simplistic, may not extract a one off technique vs a long time focus of the lab
  - Fix: potentially train a transformer model to extract keywords from publication data
- publication: paywalled articles are not aceesible
  - use abstracts for now


# Current TODO
- collection engine specifically only accepts only HTML parsing for now
  - add support for json/api formats
- possible generalisation to genetics page strcuture
  - test with biochem and LMB, expand to another institution later on
- 