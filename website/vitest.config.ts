import { defineConfig, mergeConfig } from "vitest/config";
import viteConfig from "./vite.config.ts";

export default mergeConfig(
    viteConfig,
    defineConfig({
        test: {
            reporters:
                process.env.VITEST_VERBOSE === "1" ? ["default"] : ["dot"],
        },
    }),
);
