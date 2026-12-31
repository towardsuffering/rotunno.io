import { type SiteDataProps } from "../types/configDataTypes";

// Update this file with your site specific information
const siteData: SiteDataProps = {
  name: "The Starter",
  // Your website's title and description (meta fields)
  title:
    "The Starter - The kitchen sink starter for SaaS, Services, Portfolio, Blog, and more websites. Remove what you don't need and deploy.",
  description:
    "Create an amazing website for your small business clients with our beautiful website theme designed using Astro and Tailwind CSS. Perfect for freelancers, developers, startups, and personal use.",

  // Your information for blog post purposes
  author: {
    name: "Cosmic Themes",
    email: "creator@cosmicthemes.com",
    twitter: "Cosmic_Themes",
  },

  // default image for meta tags if the page doesn't have an image already
  defaultImage: {
    src: "/images/og-social-v12.jpg",
    alt: "Christopher A. Rotunno, AI/ML engineer: financial intelligence, engineered. Cream glass columns stand on a grid under a sunset sky with one flagged in red, and a line of light above them climbs into its forecast.",
  },
};

export default siteData;
