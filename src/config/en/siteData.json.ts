import { type SiteDataProps } from "../types/configDataTypes";

// Update this file with your site specific information
const siteData: SiteDataProps = {
  name: "Christopher A. Rotunno",
  // Your website's title and description (meta fields)
  title:
    "Christopher A. Rotunno | AI/ML Engineer · Financial Intelligence",
  description:
    "AI/ML engineer building financial intelligence for organizations: machine learning that reads financial and operational data, flags risk early, and explains every answer in plain English. Notebooks anyone can run, and a daily Tidbit of the Day. Based in St. Augustine, FL.",

  // Your information for blog post purposes
  author: {
    name: "Christopher A. Rotunno",
    email: "chrisrotunno@icloud.com",
    twitter: "chrisrotunno",
  },

  // default image for meta tags if the page doesn't have an image already
  defaultImage: {
    src: "/images/og-social-v13.jpg",
    alt: "Christopher A. Rotunno, AI/ML engineer: financial intelligence, engineered. Cream glass columns stand on a grid under a sunset sky with one flagged in red, and a line of light above them climbs into its forecast.",
  },
};

export default siteData;
