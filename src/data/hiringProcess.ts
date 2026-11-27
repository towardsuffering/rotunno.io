/**
 * Hiring process research for companies on /jobs/ that have openings.
 *
 * Few of these companies publish their interview steps, so most of this comes from candidate reports
 * (Glassdoor, Indeed) and interview-prep guides. Each entry lists its sources and the date it was checked.
 * Companies without an entry get a page that maps only what their postings say.
 */

export interface HiringStep {
  /** short name for the box on the process map */
  label: string;
  /** one or two sentences on what happens */
  detail: string;
  /** a step that only some roles or teams use */
  optional?: boolean;
}

export interface HiringProcess {
  steps: HiringStep[];
  /** typical time from application to offer, as reported */
  timeline: string;
  /** things a candidate should know going in */
  notes: string[];
  sources: { label: string; url: string }[];
  checked: string;
}

const CHECKED = "2026-11-27";

export const HIRING: Record<string, HiringProcess> = {
  ABBV: {
    steps: [
      { label: "Apply online", detail: "Application through AbbVie's careers site." },
      { label: "HR or recruiter screen", detail: "A phone call on background, interest in the role and logistics." },
      { label: "Hiring manager", detail: "A video or phone interview with the manager who owns the role." },
      { label: "Department and leadership rounds", detail: "Some candidates report up to four rounds: HR, hiring manager, department manager, then a VP." },
      { label: "On-site interview", detail: "A final in-person round for many roles.", optional: true },
      { label: "Offer and checks", detail: "References, a background check and a drug test before the start date." },
    ],
    timeline: "About two weeks on average, with reports from a few days to more than a month.",
    notes: [
      "Candidates rate the difficulty about 5 out of 10.",
      "The number of leadership rounds grows with the seniority of the role.",
    ],
    sources: [
      { label: "Indeed interview reports", url: "https://www.indeed.com/cmp/Abbvie/interviews" },
      { label: "Zippia: AbbVie hiring process", url: "https://www.zippia.com/answers/what-is-the-hiring-process-at-abbvie" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/AbbVie-Interview-E649837-RVW92394423.htm" },
    ],
    checked: CHECKED,
  },
  ABNB: {
    steps: [
      { label: "Recruiter screen", detail: "Every role starts with a 30 to 45 minute call with a recruiter." },
      { label: "Hiring manager or technical screen", detail: "A call with the hiring manager and a peer. Engineering roles get a one-hour technical screen instead." },
      { label: "Interview loop", detail: "Several hours of rounds: past experience, behavioral and core values, plus role skills such as analytics cases or coding." },
      { label: "Team matching", detail: "Some candidates meet teams after the loop to find the right fit.", optional: true },
      { label: "Leveling and offer", detail: "The hiring manager has the biggest say; a leveling committee sets the level of the offer." },
    ],
    timeline: "Usually two to five weeks, with some reports up to two months.",
    notes: [
      "Airbnb puts weight on its core values, so expect a round on how you work with hosts, guests and teammates.",
      "Engineering-titled roles include coding rounds; analytics roles lean on SQL and product cases.",
    ],
    sources: [
      { label: "Exponent: Airbnb interview process", url: "https://www.tryexponent.com/blog/airbnb-interview-process" },
      { label: "interviewing.io: Airbnb", url: "https://interviewing.io/airbnb-interview-questions" },
      { label: "Indeed interview reports", url: "https://www.indeed.com/cmp/Airbnb/interviews" },
    ],
    checked: CHECKED,
  },
  AIT: {
    steps: [
      { label: "Recruiter outreach or application", detail: "Internal recruiters often reach out on LinkedIn; others apply online." },
      { label: "Screening call", detail: "A 30 minute screen on background and behavioral questions." },
      { label: "Department head", detail: "A remote interview with the head of the department." },
      { label: "In-person interviews", detail: "Professional roles may add technical discussion or a case scenario." },
      { label: "Personality profile", detail: "Some candidates finish with a personality profile and a debrief on the results.", optional: true },
    ],
    timeline: "Often quick; branch roles can be a single interview.",
    notes: [
      "Local hiring managers have a lot of say, so the process differs between branch and corporate roles.",
      "Expect \"tell me about a time\" behavioral questions.",
    ],
    sources: [
      { label: "Glassdoor candidate reports", url: "https://www.glassdoor.sg/Interview/Applied-Industrial-Technologies-Interview-Questions-E86.htm" },
      { label: "Comparably interview reports", url: "https://www.comparably.com/companies/applied-industrial-technologies/interviews" },
      { label: "ResumeGeni: how to apply", url: "https://resumegeni.com/companies/applied-industrial-technologies/how-to-apply" },
    ],
    checked: CHECKED,
  },
  AMAT: {
    steps: [
      { label: "Apply or recruiter contact", detail: "Online application, referral or recruiter outreach." },
      { label: "Recruiter screen", detail: "A call to review your resume, background and logistics." },
      { label: "Assessment", detail: "Used for some roles before the interviews.", optional: true },
      { label: "Manager and group interviews", detail: "One round with the group leader, then one with the group. Technical roles go deep on the domain." },
      { label: "Technical presentation", detail: "Senior and research roles may present a 30 to 45 minute project.", optional: true },
      { label: "HR and offer", detail: "An HR conversation, document checks and a written offer." },
    ],
    timeline: "About two weeks in many reports, longer for senior roles.",
    notes: [
      "Teams span software, mechanical, electrical and process engineering, so expect questions on working across disciplines.",
    ],
    sources: [
      { label: "Hyring: Applied Materials interview process", url: "https://hyring.com/jobseeker-toolkit/interview-questions/company/applied-materials" },
      { label: "TechInterview: Applied Materials guide", url: "https://www.techinterview.org/companies/applied-materials-interview-guide/" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/Applied-Materials-Interview-E1139-RVW95051887.htm" },
    ],
    checked: CHECKED,
  },
  APP: {
    steps: [
      { label: "Recruiter screen", detail: "A phone call on background and motivation." },
      { label: "Hiring manager or team call", detail: "A second call with the hiring manager or a member of the team." },
      { label: "Case study or take-home", detail: "Many candidates report a case study or take-home assignment.", optional: true },
      { label: "Final rounds", detail: "Several back-to-back interviews, often with three people." },
    ],
    timeline: "One to four weeks.",
    notes: [
      "AppLovin stresses culture fit: self-motivated, collaborative and comfortable with risk.",
      "A small company by headcount for its size, so interviewers are often senior.",
    ],
    sources: [
      { label: "Interview Query: AppLovin data scientist", url: "https://www.interviewquery.com/interview-guides/applovin-data-scientist" },
      { label: "Comparably interview reports", url: "https://www.comparably.com/companies/applovin/interviews" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/AppLovin-Interview-E576360-RVW92545787.htm" },
    ],
    checked: CHECKED,
  },
  AVY: {
    steps: [
      { label: "Apply, referral or recruiter", detail: "Candidates come in through all three." },
      { label: "Personality assessment", detail: "Some candidates take an online personality assessment early.", optional: true },
      { label: "HR phone interview", detail: "About 45 minutes with HR." },
      { label: "Hiring manager call", detail: "A shorter call with the hiring manager." },
      { label: "Panel interviews", detail: "Small panels of one or two people: HR, the hiring manager and colleagues." },
      { label: "References and offer", detail: "References are requested at the final stage." },
    ],
    timeline: "From about a week to a few months.",
    notes: ["Follow-up speed varies; asking the recruiter for a timeline after each round helps."],
    sources: [
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/Avery-Dennison-Interview-E65-RVW42411170.htm" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.co.uk/Interview/Avery-Dennison-Interview-E65-RVW43613202.htm" },
    ],
    checked: CHECKED,
  },
  EQT: {
    steps: [
      { label: "Apply online", detail: "Applications go through EQT's Greenhouse board." },
      { label: "Recorded video interview", detail: "A pre-recorded video screen. EQT's HR team calls it a standard step before any live interview." },
      { label: "HR or hiring manager call", detail: "A live phone or video screen." },
      { label: "Panel interviews", detail: "Video or in-person panels on skills, working style and leadership; some meet several managers." },
      { label: "Offer", detail: "Decision and offer." },
    ],
    timeline: "About one to three months.",
    notes: [
      "EQT's job board says it does not accept applications from people in California, New Jersey or New York at the time of applying.",
      "Practice the recorded video format before starting it.",
    ],
    sources: [
      { label: "Glassdoor: EQT on its video pre-screen", url: "https://www.glassdoor.com/Interview/EQT-Corporation-Interview-E233-RVW15196849.htm" },
      { label: "EQT Greenhouse job board", url: "https://job-boards.greenhouse.io/eqtcorporation/jobs/5054529008" },
    ],
    checked: CHECKED,
  },
  HAS: {
    steps: [
      { label: "Apply online", detail: "Applications go through Hasbro's Greenhouse board." },
      { label: "HR screen", detail: "A phone screen with HR." },
      { label: "Hiring manager", detail: "An interview with the hiring manager." },
      { label: "Leadership and team rounds", detail: "Video interviews with senior leaders, and sometimes the team." },
      { label: "Offer", detail: "Decision and offer." },
    ],
    timeline: "About 28 days on average.",
    notes: [
      "Expect \"Why Hasbro?\" and \"What do you know about Hasbro?\": know the brands and the digital gaming side.",
      "Some candidates say the rounds focus on getting to know you more than technical questions.",
    ],
    sources: [
      { label: "Glassdoor: Hasbro hiring process", url: "https://www.glassdoor.com/FAQ/Hasbro-Question-FAQ200095-E890.htm" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/Hasbro-Interview-E890-RVW105058622.htm" },
    ],
    checked: CHECKED,
  },
  IEX: {
    steps: [
      { label: "HR screen", detail: "Screening questions with HR." },
      { label: "Hiring manager call", detail: "A phone interview with the hiring manager." },
      { label: "Team conversation", detail: "A Microsoft Teams call with a team member." },
      { label: "Assessment", detail: "Some candidates complete an assessment mid-process.", optional: true },
      { label: "On-site panel", detail: "A site visit for a final panel, sometimes three hours or more." },
    ],
    timeline: "About 29 days on average.",
    notes: ["IDEX runs many business units, so steps differ by unit and location."],
    sources: [
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/IDEX-Interview-E344-RVW84347199.htm" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/IDEX-Interview-E344-RVW71764813.htm" },
    ],
    checked: CHECKED,
  },
  OKTA: {
    steps: [
      { label: "Recruiter screen", detail: "A call with an internal recruiter." },
      { label: "Hiring manager", detail: "A short call with the hiring manager, sometimes followed by a longer second one." },
      { label: "Online assessment or take-home", detail: "Technical roles often get a CodeSignal test or take-home.", optional: true },
      { label: "Technical interview", detail: "A discussion with two people from the team." },
      { label: "Final panel", detail: "A panel interview to close." },
    ],
    timeline: "Two weeks to about three months.",
    notes: ["A process can end early if the hiring manager finds a stronger fit, so ask about the timeline up front."],
    sources: [
      { label: "4 Day Week: Okta interview process", url: "https://4dayweek.io/interview-process/okta" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.co.in/Interview/Okta-Interview-E444756-RVW101256140.htm" },
    ],
    checked: CHECKED,
  },
  PH: {
    steps: [
      { label: "Apply online", detail: "Application through Parker's careers site." },
      { label: "Recruiter screen", detail: "A short phone call with a recruiter or HR." },
      { label: "Hiring manager", detail: "A one-on-one interview with the hiring manager." },
      { label: "Panel or team interviews", detail: "Some roles meet a panel; office roles may add a case study.", optional: true },
      { label: "Checks and offer", detail: "Assessments and reference checks for some roles before the offer." },
    ],
    timeline: "From about a week to a few months.",
    notes: ["Finance and corporate roles can run five rounds up to the CFO; plant roles are much shorter."],
    sources: [
      { label: "JobzMall: Parker Hannifin hiring", url: "https://www.jobzmall.com/parker-hannifin/faqs/what-is-the-hiring-process-like-at-parker-hannifin" },
      { label: "Interview Query: Parker product manager", url: "https://www.interviewquery.com/interview-guides/parker-hannifin-product-manager" },
    ],
    checked: CHECKED,
  },
  TECH: {
    steps: [
      { label: "Apply or referral", detail: "Online application or employee referral." },
      { label: "Phone screen", detail: "A first screen by phone." },
      { label: "HR interview", detail: "A conversation with HR, often on Microsoft Teams." },
      { label: "Hiring manager and team", detail: "Technical and behavioral questions; lab roles may include a site visit." },
      { label: "Presentation", detail: "Senior roles may present and spend a day in one-on-ones.", optional: true },
    ],
    timeline: "Two to four weeks.",
    notes: ["Candidates rate the difficulty about 7 out of 10 on Indeed."],
    sources: [
      { label: "Indeed interview reports", url: "https://ca.indeed.com/cmp/Bio--techne/interviews" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/Bio-Techne-Interview-E2231-RVW80459215.htm" },
    ],
    checked: CHECKED,
  },
  WDC: {
    steps: [
      { label: "Apply", detail: "Careers site, referral, recruiter or LinkedIn." },
      { label: "Phone or video screen", detail: "A first screen with a recruiter." },
      { label: "Assessment", detail: "A technical or skills test for some roles.", optional: true },
      { label: "Hiring manager and panel", detail: "A hiring manager interview, then a panel of several interviewers." },
      { label: "HR and offer", detail: "An HR conversation, background check and offer." },
    ],
    timeline: "Two weeks to about three months.",
    notes: ["Western Digital warns candidates never to pay or share sensitive documents with an unverified recruiter."],
    sources: [
      { label: "Western Digital careers", url: "https://www.westerndigital.com/en-ap/careers" },
      { label: "Hyring: Western Digital interview process", url: "https://hyring.com/jobseeker-toolkit/interview-questions/company/western-digital" },
      { label: "Glassdoor candidate report", url: "https://www.glassdoor.com/Interview/WD-Interview-E1067-RVW83353588.htm" },
    ],
    checked: CHECKED,
  },
};
