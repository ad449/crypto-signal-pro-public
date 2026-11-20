const path = require('path');
const HtmlWebpackPlugin = require('html-webpack-plugin');
const CopyWebpackPlugin = require('copy-webpack-plugin');

const src  = path.resolve(__dirname, 'src');
const dist = path.resolve(__dirname, 'dist');
const isDev = process.env.NODE_ENV !== 'production';

const tsRule = {
  test: /\.(ts|tsx)$/,
  exclude: /node_modules/,
  loader: 'ts-loader',
  options: { transpileOnly: true },
};
const cssRule = {
  test: /\.css$/,
  use: ['style-loader', 'css-loader'],
};
const resolveConfig = {
  extensions: ['.ts', '.tsx', '.js', '.json'],
  alias: {
    '@shared':     path.join(src, 'shared'),
    '@popup':      path.join(src, 'popup'),
    '@workers':    path.join(src, 'workers'),
    '@background': path.join(src, 'background'),
    '@content':    path.join(src, 'content'),
  },
};

// ── Config 1: Background + Content (must be self-contained, no chunk loading) ─
const bgConfig = {
  name: 'bg',
  mode: isDev ? 'development' : 'production',
  target: 'web',
  devtool: isDev ? 'inline-source-map' : false,
  entry: {
    background: path.join(src, 'background', 'index.ts'),
    content:    path.join(src, 'content',    'index.ts'),
  },
  output: { path: dist, filename: '[name].js', clean: false, publicPath: '' },
  resolve: resolveConfig,
  module: { rules: [tsRule, cssRule] },
  optimization: { splitChunks: false, runtimeChunk: false },
  plugins: [
    new CopyWebpackPlugin({
      patterns: [
        { from: path.join(src, 'manifest.json'), to: dist },
        { from: path.join(src, 'assets', 'icons'), to: path.join(dist, 'icons'), noErrorOnMissing: true },
      ],
    }),
  ],
  performance: { hints: false },
  stats: { colors: true, modules: false, assets: true },
};

// ── Config 2: Popup (React UI — can use chunks, loaded via HTML script tags) ──
const popupConfig = {
  name: 'popup',
  mode: isDev ? 'development' : 'production',
  target: 'web',
  devtool: isDev ? 'inline-source-map' : false,
  entry: { popup: path.join(src, 'popup', 'index.tsx'), performance: path.join(src, 'popup', 'performance.tsx'), chart: path.join(src, 'popup', 'chart.tsx') },
  output: { path: dist, filename: '[name].js', clean: false, publicPath: '' },
  resolve: resolveConfig,
  module: { rules: [tsRule, cssRule] },
  optimization: {
    splitChunks: {
      chunks: 'all',
      cacheGroups: {
        // React in its own chunk
        react: {
          test: /[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/,
          name: 'vendor-react',
          chunks: 'all',
          priority: 20,
        },
        // Lightweight-charts in its own chunk
        charts: {
          test: /[\\/]node_modules[\\/]lightweight-charts[\\/]/,
          name: 'vendor-charts',
          chunks: 'all',
          priority: 10,
        },
        // Webextension-polyfill
        polyfill: {
          test: /[\\/]node_modules[\\/]webextension-polyfill[\\/]/,
          name: 'vendor-polyfill',
          chunks: 'all',
          priority: 5,
        },
      },
    },
    runtimeChunk: { name: 'runtime' },
  },
  plugins: [
    new HtmlWebpackPlugin({
      template: path.join(src, 'popup', 'popup.html'),
      filename: 'popup.html',
      chunks: ['runtime', 'vendor-polyfill', 'vendor-react', 'vendor-charts', 'popup'],
      chunksSortMode: 'manual',
      inject: 'body',
    }),
    new HtmlWebpackPlugin({
      template: path.join(src, 'performance.html'),
      filename: 'performance.html',
      chunks: ['runtime', 'vendor-polyfill', 'vendor-react', 'performance'],
      chunksSortMode: 'manual',
      inject: 'body',
    }),
    new HtmlWebpackPlugin({
      template: path.join(src, 'popup', 'chart.html'),
      filename: 'chart.html',
      chunks: ['runtime', 'vendor-polyfill', 'vendor-react', 'vendor-charts', 'chart'],
      chunksSortMode: 'manual',
      inject: 'body',
    }),
    new CopyWebpackPlugin({
      patterns: [
        { from: path.join(src, 'dashboard.html'), to: path.join(dist, 'dashboard.html') },
        { from: path.join(src, 'trader.html'),    to: path.join(dist, 'trader.html')    },
        { from: path.join(src, 'trader.js'),      to: path.join(dist, 'trader.js')      },
      ],
    }),
  ],
  performance: { hints: false },
  stats: { colors: true, modules: false, assets: true },
};

// ── Config 3: Web Worker ──────────────────────────────────────────────────────
const workerConfig = {
  name: 'worker',
  mode: isDev ? 'development' : 'production',
  target: 'webworker',
  devtool: isDev ? 'inline-source-map' : false,
  entry: { 'workers/signalWorker': path.join(src, 'workers', 'signalWorker.ts') },
  output: { path: dist, filename: '[name].js', clean: false, publicPath: '' },
  resolve: resolveConfig,
  module: { rules: [tsRule] },
  optimization: { splitChunks: false, runtimeChunk: false },
  plugins: [],
  performance: { hints: false },
  stats: { colors: true, modules: false, assets: true },
};

module.exports = [bgConfig, popupConfig, workerConfig];
