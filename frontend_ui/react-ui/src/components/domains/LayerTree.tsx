/**
 * Hierarchical Layer Tree Component
 * Displays layers in a tree structure matching Google Earth SPC outlooks
 * Structure: Files → Hazard Types (Tornado, Wind, Hail, Categorical) → Individual Layers
 * 
 * Toggle behavior: Checkbox click = toggle visibility on map
 */
import React, { useState, useMemo, useEffect } from 'react';
import { Layer } from '../../context/AppContext';
import './LayerTree.css';

interface LayerTreeNode {
  type: 'file' | 'hazard' | 'layer';
  name: string;
  key: string;
  children?: LayerTreeNode[];
  layerData?: Layer;
  isExpanded: boolean;
  isVisible: boolean;
  color?: string;
  featureCount: number;
  filename?: string;
  icon?: string;
}

// Hazard type display configuration
const HAZARD_CONFIG: { [key: string]: { icon: string; order: number; displayName: string } } = {
  'Categorical': { icon: '📊', order: 1, displayName: 'Categorical' },
  'Tornado': { icon: '🌪️', order: 2, displayName: 'Tornado' },
  'Wind': { icon: '💨', order: 3, displayName: 'Wind' },
  'Hail': { icon: '🧊', order: 4, displayName: 'Hail' },
  'SigTornado': { icon: '⚠️', order: 5, displayName: 'Sig Tornado' },
  'SigWind': { icon: '⚠️', order: 6, displayName: 'Sig Wind' },
  'SigHail': { icon: '⚠️', order: 7, displayName: 'Sig Hail' },
  'Other': { icon: '📍', order: 99, displayName: 'Other' },
};

// Order for probability percentages (lower risk first, like Google Earth)
const PROBABILITY_ORDER: { [key: string]: number } = {
  '2%': 1,
  '5%': 2,
  '10%': 3,
  '15%': 4,
  '30%': 5,
  '45%': 6,
  '60%': 7,
};

// Order for categorical risk levels (lower risk first)
const CATEGORICAL_ORDER: { [key: string]: number } = {
  'General Thunder': 1,
  'Marginal': 2,
  'Marginal Risk': 2,
  'Slight': 3,
  'Slight Risk': 3,
  'Enhanced': 4,
  'Enhanced Risk': 4,
  'Moderate': 5,
  'Moderate Risk': 5,
  'High': 6,
  'High Risk': 6,
};

interface LayerTreeProps {
  layers: Layer[];
  visibleLayers: Set<string>;
  onToggleVisibility: (key: string) => void;
  onDelete: (key: string) => void;
  onDeleteFile?: (filename: string) => void; // Delete all layers from a file at once
  disabled?: boolean; // When true, checkboxes are disabled (domain executed)
}

/**
 * Extract hazard category from layer based on folder path
 */
const getHazardCategory = (layer: Layer): string => {
  const features = layer.geojson.features || [];
  if (features.length === 0) return 'Other';
  
  const props = features[0].properties || {};
  const folderPath = (props.folder_path || '').toLowerCase();
  
  // Check folder path first - this matches the KML structure
  if (folderPath.includes('sigtorn')) return 'SigTornado';
  if (folderPath.includes('sigwind')) return 'SigWind';
  if (folderPath.includes('sighail')) return 'SigHail';
  if (folderPath.includes('_torn')) return 'Tornado';
  if (folderPath.includes('_wind')) return 'Wind';
  if (folderPath.includes('_hail')) return 'Hail';
  if (folderPath.includes('_cat')) return 'Categorical';
  
  // Check hazard_type from properties
  if (props.hazard_type) {
    const ht = props.hazard_type.toLowerCase();
    if (ht.includes('tornado')) return 'Tornado';
    if (ht.includes('wind')) return 'Wind';
    if (ht.includes('hail')) return 'Hail';
  }
  
  // Check for categorical_risk
  if (props.categorical_risk) {
    return 'Categorical';
  }
  
  return 'Other';
};

/**
 * Get display name for a layer (the label shown in the tree)
 */
const getLayerDisplayName = (layer: Layer): string => {
  const features = layer.geojson.features || [];
  if (features.length === 0) return layer.name;
  
  const props = features[0].properties || {};
  
  // Use the placemark name from KML (like "General Thunder", "2%", "Marginal Risk")
  if (props.name && props.name !== 'Unnamed Placemark') {
    return props.name;
  }
  
  // Check for hazard probability
  if (props.hazard_probability) {
    return props.hazard_probability;
  }
  
  // Check for categorical risk level
  if (props.categorical_risk) {
    return props.categorical_risk;
  }
  
  // Check for significant hazard
  if (props.is_significant) {
    return 'Significant Severe';
  }
  
  // Fallback to layer name
  return layer.name || 'Unnamed';
};

/**
 * Get sort order for a layer within its hazard category
 */
const getLayerSortOrder = (layer: Layer): number => {
  const displayName = getLayerDisplayName(layer);
  
  // Check probability order
  if (PROBABILITY_ORDER[displayName] !== undefined) {
    return PROBABILITY_ORDER[displayName];
  }
  
  // Check categorical order
  if (CATEGORICAL_ORDER[displayName] !== undefined) {
    return CATEGORICAL_ORDER[displayName];
  }
  
  // Significant severe
  if (displayName.toLowerCase().includes('significant')) {
    return 100;
  }
  
  return 50;
};

export const LayerTree: React.FC<LayerTreeProps> = ({
  layers,
  visibleLayers,
  onToggleVisibility,
  onDelete,
  onDeleteFile,
  disabled = false, // When true, checkboxes are disabled (domain executed)
}) => {
  const [expandedNodes, setExpandedNodes] = useState<Set<string>>(new Set());
  
  // Auto-expand all nodes on first load for better visibility
  useEffect(() => {
    if (layers.length === 0) {
      return;
    }
    setExpandedNodes((previous) => {
      if (previous.size > 0) {
        return previous;
      }
      const allKeys = new Set<string>();
      layers.forEach((layer) => {
        const filename = layer.filename || 'Uploaded Layers';
        const fileKey = `file_${filename}`;
        const hazardType = getHazardCategory(layer);
        const hazardKey = `${fileKey}_${hazardType}`;
        allKeys.add(fileKey);
        allKeys.add(hazardKey);
      });
      return allKeys;
    });
  }, [layers]);

  // Organize layers into hierarchical tree structure grouped by hazard type
  const treeData = useMemo(() => {
    // Structure: { filename: { hazardType: Layer[] } }
    const groups: { [filename: string]: { [hazardType: string]: Layer[] } } = {};

    // Group layers by filename first, then by hazard type
    layers.forEach((layer) => {
      const filename = layer.filename || 'Uploaded Layers';
      if (!groups[filename]) {
        groups[filename] = {};
      }

      const hazardType = getHazardCategory(layer);
      
      if (!groups[filename][hazardType]) {
        groups[filename][hazardType] = [];
      }
      
      // Only add if not already present (prevent duplicates)
      const exists = groups[filename][hazardType].some(l => l.key === layer.key);
      if (!exists) {
        groups[filename][hazardType].push(layer);
      }
    });

    // Convert to tree structure
    const treeNodes: LayerTreeNode[] = [];

    Object.entries(groups).forEach(([filename, hazardGroups]) => {
      const fileKey = `file_${filename}`;
      const fileNode: LayerTreeNode = {
        type: 'file',
        name: filename,
        key: fileKey,
        children: [],
        isExpanded: expandedNodes.has(fileKey),
        isVisible: false,
        featureCount: 0,
        filename,
      };

      // Sort hazard types by configured order
      const sortedHazardTypes = Object.keys(hazardGroups).sort((a, b) => {
        const orderA = HAZARD_CONFIG[a]?.order ?? 99;
        const orderB = HAZARD_CONFIG[b]?.order ?? 99;
        return orderA - orderB;
      });

      sortedHazardTypes.forEach((hazardType) => {
        const hazardLayers = hazardGroups[hazardType];
        const hazardKey = `${fileKey}_${hazardType}`;
        const config = HAZARD_CONFIG[hazardType] || HAZARD_CONFIG['Other'];
        
        const hazardNode: LayerTreeNode = {
          type: 'hazard',
          name: config.displayName,
          key: hazardKey,
          children: [],
          isExpanded: expandedNodes.has(hazardKey),
          isVisible: false,
          featureCount: 0,
          icon: config.icon,
        };

        // Sort layers within hazard type by probability/risk order
        const sortedLayers = [...hazardLayers].sort((a, b) => {
          return getLayerSortOrder(a) - getLayerSortOrder(b);
        });

        sortedLayers.forEach((layer) => {
          const color = layer.geojson.features[0]?.properties?.color || '#888888';
          const displayName = getLayerDisplayName(layer);
          
          const layerNode: LayerTreeNode = {
            type: 'layer',
            name: displayName,
            key: layer.key,
            layerData: layer,
            isExpanded: false,
            isVisible: visibleLayers.has(layer.key),
            color,
            featureCount: layer.geojson.features.length,
          };
          
          hazardNode.children!.push(layerNode);
          hazardNode.featureCount += layerNode.featureCount;
        });

        if (hazardNode.children!.length > 0) {
          fileNode.children!.push(hazardNode);
          fileNode.featureCount += hazardNode.featureCount;
        }
      });

      if (fileNode.children!.length > 0) {
        treeNodes.push(fileNode);
      }
    });

    return treeNodes;
  }, [layers, visibleLayers, expandedNodes]);

  const toggleExpand = (key: string) => {
    const newExpanded = new Set(expandedNodes);
    if (newExpanded.has(key)) {
      newExpanded.delete(key);
    } else {
      newExpanded.add(key);
    }
    setExpandedNodes(newExpanded);
  };

  /**
   * Toggle visibility for a single layer or all layers under a node
   */
  const handleToggleVisibility = (node: LayerTreeNode, setVisible: boolean) => {
    if (node.type === 'layer') {
      // Direct toggle for individual layer
      onToggleVisibility(node.key);
    } else if (node.children) {
      // Toggle all children
      const toggleAll = (n: LayerTreeNode) => {
        if (n.type === 'layer') {
          const currentlyVisible = visibleLayers.has(n.key);
          if (currentlyVisible !== setVisible) {
            onToggleVisibility(n.key);
          }
        } else if (n.children) {
          n.children.forEach(toggleAll);
        }
      };
      node.children.forEach(toggleAll);
    }
  };

  /**
   * Get visibility state for a node (for parent checkboxes)
   */
  const getNodeVisibilityState = (node: LayerTreeNode): 'all' | 'some' | 'none' => {
    if (node.type === 'layer') {
      return visibleLayers.has(node.key) ? 'all' : 'none';
    }

    if (!node.children || node.children.length === 0) {
      return 'none';
    }

    let visibleCount = 0;
    let totalCount = 0;

    const countVisibility = (n: LayerTreeNode) => {
      if (n.type === 'layer') {
        totalCount++;
        if (visibleLayers.has(n.key)) {
          visibleCount++;
        }
      } else if (n.children) {
        n.children.forEach(countVisibility);
      }
    };
    node.children.forEach(countVisibility);

    if (visibleCount === 0) return 'none';
    if (visibleCount === totalCount) return 'all';
    return 'some';
  };

  // Note: onDelete is kept for potential single-layer deletion but file deletion uses onDeleteFile
  void onDelete;

  const renderNode = (node: LayerTreeNode, depth: number = 0): React.ReactNode => {
    const visibilityState = getNodeVisibilityState(node);
    const isChecked = visibilityState === 'all';
    const isIndeterminate = visibilityState === 'some';

    return (
      <div key={node.key} className={`tree-node tree-node-${node.type}`}>
        <div className="tree-node-header" style={{ paddingLeft: `${depth * 16}px` }}>
          {/* Expand/collapse for parent nodes */}
          {node.type !== 'layer' ? (
            <button
              className="tree-expand-button"
              onClick={() => toggleExpand(node.key)}
              aria-label={node.isExpanded ? 'Collapse' : 'Expand'}
            >
              {node.isExpanded ? '▼' : '▶'}
            </button>
          ) : (
            <span className="tree-spacer" />
          )}

          {/* Visibility checkbox - click to toggle on/off */}
          <input
            type="checkbox"
            className="tree-checkbox"
            checked={isChecked}
            disabled={disabled}
            ref={(el) => {
              if (el) el.indeterminate = isIndeterminate;
            }}
            onChange={(e) => handleToggleVisibility(node, e.target.checked)}
            title={disabled ? 'Domain is locked' : (isChecked ? 'Click to hide' : 'Click to show')}
          />

          {/* Icon for hazard type nodes */}
          {node.type === 'hazard' && node.icon && (
            <span className="tree-hazard-icon">{node.icon}</span>
          )}

          {/* Color square for layers */}
          {node.type === 'layer' && node.color && (
            <span 
              className="color-square" 
              style={{ backgroundColor: node.color }}
            />
          )}

          {/* Node name - clickable to toggle visibility for layers (if not disabled) */}
          <span 
            className="tree-node-name" 
            title={node.name}
            onClick={() => {
              if (node.type === 'layer' && !disabled) {
                onToggleVisibility(node.key);
              }
            }}
            style={{ cursor: (node.type === 'layer' && !disabled) ? 'pointer' : 'default' }}
          >
            {node.name}
          </span>

          {/* Feature count */}
          <span className="tree-feature-count">({node.featureCount})</span>

          {/* Delete button for files - deletes all layers from that file at once */}
          {node.type === 'file' && onDeleteFile && node.filename && (
            <button
              className="tree-delete-button"
              onClick={() => onDeleteFile(node.filename!)}
              title="Delete all layers from this file"
            >
              ×
            </button>
          )}
        </div>

        {/* Children */}
        {node.isExpanded && node.children && (
          <div className="tree-children">
            {node.children.map((child) => renderNode(child, depth + 1))}
          </div>
        )}
      </div>
    );
  };

  if (treeData.length === 0) {
    return <div className="tree-empty">No layers loaded</div>;
  }

  return <div className="layer-tree">{treeData.map((node) => renderNode(node))}</div>;
};
